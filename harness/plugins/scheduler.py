"""Zamanlanmış görevler (ctx.scheduler) ve ilgili ajan araçları.

Bir görev cron ifadesiyle tekrarlanır ya da ``run_at`` zamanında bir kez çalışır.
Tetiklendiğinde yeni bir oturum açar (ya da aynı oturumu sürdürür) ve prompt'u
etkileşimsiz bir ajana verir. Görevler SQLite'ta tutulur; süreç yeniden başlasa
da kaybolmaz. Zamanlar sunucunun yerel saat dilimindedir.
"""
from __future__ import annotations

import asyncio
import json
import datetime as dt
import logging
import time
from typing import Any

from croniter import croniter
from pydantic import BaseModel, Field

from harness.plugins.tools import ToolExecution, add_tool, tool

name = "scheduler"
inject = ("db", "agents", "tools")
log = logging.getLogger("harness.scheduler")

SCHEMA = """
CREATE TABLE IF NOT EXISTS schedules (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    owner_id INTEGER NOT NULL,
    name TEXT NOT NULL,
    prompt TEXT NOT NULL,
    cron TEXT,
    run_at REAL,
    mode TEXT NOT NULL DEFAULT 'read-only',
    model TEXT,
    reuse_session INTEGER NOT NULL DEFAULT 0,
    session_id TEXT,
    enabled INTEGER NOT NULL DEFAULT 1,
    next_run REAL,
    last_run REAL,
    last_status TEXT,
    last_session_id TEXT,
    paths TEXT,
    created_at REAL NOT NULL
);
"""

def decode(row: dict[str, Any] | None) -> dict[str, Any] | None:
    """``paths`` sütunu (JSON) → ``[{"path", "write"}]``."""
    if row is not None and not isinstance(row.get("paths"), list):
        try:
            row["paths"] = json.loads(row.get("paths") or "[]")
        except ValueError:
            row["paths"] = []
    return row


TICK_SECONDS = 15
TZ: dt.tzinfo | None = None  # apply() içinde ayarlanır; None = sunucunun yerel saati


def load_timezone(name_: str | None) -> dt.tzinfo | None:
    if not name_:
        return None
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(name_)
    except Exception as exc:  # tzdata yoksa ya da ad hatalıysa yerel saate düş
        log.warning("saat dilimi yüklenemedi (%s): %s; sunucu yerel saati kullanılacak", name_, exc)
        return None


def next_time(cron: str | None, run_at: float | None, after: float) -> float | None:
    if cron:
        base = dt.datetime.fromtimestamp(after, TZ) if TZ else dt.datetime.fromtimestamp(after).astimezone()
        return croniter(cron, base).get_next(float)
    if run_at and run_at > after:
        return run_at
    return None


def fmt(ts: float | None) -> str:
    if not ts:
        return "-"
    d = dt.datetime.fromtimestamp(ts, TZ) if TZ else dt.datetime.fromtimestamp(ts)
    return d.isoformat(timespec="minutes")


def tz_name() -> str:
    if TZ is not None:
        return str(TZ)
    return dt.datetime.now().astimezone().tzname() or "yerel"


class Scheduler:
    def __init__(self, ctx) -> None:
        self.ctx = ctx
        self.db = ctx.db
        self.running: set[int] = set()
        self._tasks: set[asyncio.Task] = set()  # arka plan görevlerine güçlü referans

    @staticmethod
    def validate(cron: str | None, run_at: float | None) -> None:
        if not cron and not run_at:
            raise ValueError("Tekrarlayan görev için cron ifadesi ya da tek seferlik görev için zaman girin")
        if cron and run_at:
            raise ValueError("cron ve tek seferlik zaman aynı anda verilemez")
        if cron:
            fields = cron.split()
            if len(fields) != 5:
                raise ValueError(f"cron ifadesi 5 alandan oluşmalı (dakika saat gün ay haftagünü), "
                                 f"'{cron}' içinde {len(fields)} alan var")
            if not croniter.is_valid(cron):
                raise ValueError(f"geçersiz cron ifadesi: {cron}")
        if run_at and run_at < time.time() - 60:
            raise ValueError("seçilen zaman geçmişte kalıyor")

    async def create(self, owner_id: int, *, name: str, prompt: str, cron: str | None = None,
                     run_at: float | None = None, mode: str = "read-only", model: str | None = None,
                     reuse_session: bool = False, enabled: bool = True,
                     paths: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        self.validate(cron, run_at)
        if mode not in ("auto", "ask", "read-only"):
            raise ValueError("mode auto, ask ya da read-only olmalı")
        paths = self.check_paths(owner_id, paths)
        now = time.time()
        sid = await self.db.execute(
            "INSERT INTO schedules(owner_id,name,prompt,cron,run_at,mode,model,reuse_session,enabled,next_run,paths,"
            "created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (owner_id, name, prompt, cron, run_at, mode, model, int(reuse_session), int(enabled),
             next_time(cron, run_at, now), json.dumps(paths, ensure_ascii=False), now),
        )
        await self.ctx.emit("schedule/changed", owner_id)
        return await self.get(sid, owner_id)

    def check_paths(self, owner_id: int, paths: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
        """Görevin erişebileceği yollar: yalnızca burada tanımlananlar (ve altları) + kullanıcının çalışma dizini."""
        if not paths:
            return []
        access = self.ctx.get("access")
        if access is None:
            raise ValueError("klasör erişimi eklentisi (access) kapalı; göreve yol tanımlanamaz")
        return access.validate_paths(owner_id, paths)

    async def get(self, sid: int, owner_id: int | None = None) -> dict[str, Any] | None:
        row = decode(await self.db.fetchone("SELECT * FROM schedules WHERE id=?", (sid,)))
        if row and owner_id is not None and row["owner_id"] != owner_id:
            return None
        return row

    async def list(self, owner_id: int | None = None) -> list[dict[str, Any]]:
        if owner_id is None:
            return [decode(r) for r in await self.db.fetchall("SELECT * FROM schedules ORDER BY id")]
        return [decode(r) for r in
                await self.db.fetchall("SELECT * FROM schedules WHERE owner_id=? ORDER BY id", (owner_id,))]

    async def update(self, sid: int, owner_id: int, **fields: Any) -> dict[str, Any]:
        row = await self.get(sid, owner_id)
        if row is None:
            raise KeyError("görev bulunamadı")
        allowed = {"name", "prompt", "cron", "run_at", "mode", "model", "reuse_session", "enabled", "paths"}
        fields = {k: v for k, v in fields.items() if k in allowed}
        if "paths" in fields:
            fields["paths"] = json.dumps(self.check_paths(owner_id, fields["paths"]), ensure_ascii=False)
        merged = {**row, **fields}
        if "cron" in fields or "run_at" in fields:
            self.validate(merged["cron"], merged["run_at"])
        merged["next_run"] = next_time(merged["cron"], merged["run_at"], time.time()) if merged["enabled"] else None
        cols = list(fields) + ["next_run"]
        await self.db.execute(
            f"UPDATE schedules SET {', '.join(f'{c}=?' for c in cols)} WHERE id=?",
            (*[int(merged[c]) if isinstance(merged[c], bool) else merged[c] for c in cols], sid),
        )
        await self.ctx.emit("schedule/changed", owner_id)
        return await self.get(sid)

    async def delete(self, sid: int, owner_id: int) -> None:
        if await self.get(sid, owner_id) is None:
            raise KeyError("görev bulunamadı")
        await self.db.execute("DELETE FROM schedules WHERE id=?", (sid,))
        await self.ctx.emit("schedule/changed", owner_id)

    async def run_now(self, sid: int, owner_id: int) -> str:
        row = await self.get(sid, owner_id)
        if row is None:
            raise KeyError("görev bulunamadı")
        return await self._fire(row, reschedule=False)

    async def _fire(self, row: dict[str, Any], *, reschedule: bool = True) -> str:
        sid = row["id"]
        now = time.time()
        if reschedule:
            nxt = next_time(row["cron"], None, now) if row["cron"] else None
            await self.db.execute("UPDATE schedules SET next_run=?, enabled=? WHERE id=?",
                                  (nxt, 1 if nxt else 0, sid))
        agent = None
        if row["reuse_session"] and row["session_id"]:
            agent = await self.ctx.agents.open(row["session_id"])
        if agent is None:
            agent = await self.ctx.agents.create(row["owner_id"], origin="schedule", mode=row["mode"],
                                                 model=row["model"], title=f"⏰ {row['name']}")
            if row["reuse_session"]:
                await self.db.execute("UPDATE schedules SET session_id=? WHERE id=?", (agent.id, sid))
        # Görevin erişebileceği yollar yalnızca tanımındakilerdir (altları dahil); alt ajanlar da bunlarla sınırlıdır.
        # Bellekte tutulur: görev tanımı değişince bir sonraki çalışmada geçerli olur, günlüğe izin olayı yazılmaz.
        agent.extra_roots = [dict(p) for p in (row.get("paths") or [])]
        await self.db.execute("UPDATE schedules SET last_run=?, last_status='running', last_session_id=? WHERE id=?",
                              (now, agent.id, sid))
        await self.ctx.emit("schedule/changed", row["owner_id"])

        async def runner() -> None:
            self.running.add(sid)
            try:
                res = await agent.run(row["prompt"], source="schedule")
                status = res["status"]
            except Exception as exc:
                log.exception("zamanlanmış görev hatası: %s", sid)
                status = f"error: {exc}"
            finally:
                self.running.discard(sid)
            await self.db.execute("UPDATE schedules SET last_status=? WHERE id=?", (status, sid))
            await self.ctx.emit("schedule/changed", row["owner_id"])
            await self.ctx.emit("schedule/finished", row, agent, status)

        task = asyncio.create_task(runner(), name=f"schedule-{sid}")
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return agent.id

    async def tick(self) -> None:
        now = time.time()
        due = [decode(r) for r in await self.db.fetchall(
            "SELECT * FROM schedules WHERE enabled=1 AND next_run IS NOT NULL AND next_run<=?", (now,))]
        for row in due:
            if row["id"] in self.running:
                # önceki çalışma bitmeden tekrar başlatma; bir sonraki zamana kaydır
                nxt = next_time(row["cron"], None, now) if row["cron"] else None
                await self.db.execute("UPDATE schedules SET next_run=? WHERE id=?", (nxt, row["id"]))
                continue
            await self._fire(row)

    async def loop(self) -> None:
        while True:
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("zamanlayıcı döngüsü hatası")
            await asyncio.sleep(TICK_SECONDS)


# ------------------------------------------------------------------ araçlar
class CreateArgs(BaseModel):
    name: str = Field(description="Görevin kısa adı")
    prompt: str = Field(description="Tetiklendiğinde ajana verilecek, kendi içinde eksiksiz talimat")
    cron: str | None = Field(None, description="Tekrarlayan görevler için 5 alanlı cron, örn. '0 9 * * 1-5'")
    run_at: str | None = Field(None, description="Tek seferlik görev için ISO zaman, örn. 2026-11-06T09:00 "
                                                 "(görev saat diliminde)")


@tool(description="Zamanlanmış görev oluşturur. Ya cron (tekrarlayan) ya da run_at (tek sefer) ver. "
                  "Zamanlar sunucunun yerel saatindedir.")
async def schedule_create(ex: ToolExecution, args: CreateArgs) -> str:
    run_at = None
    if args.run_at:
        parsed = dt.datetime.fromisoformat(args.run_at)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=TZ) if TZ else parsed.astimezone()
        run_at = parsed.timestamp()
    # ajanın oluşturduğu görev, kendi oturumundan daha geniş yetki alamaz
    mode = "auto" if ex.agent.mode == "auto" else "read-only"
    row = await ex.agent.ctx.scheduler.create(ex.user_id, name=args.name, prompt=args.prompt,
                                              cron=args.cron, run_at=run_at, mode=mode, model=ex.agent.model)
    return f"Görev #{row['id']} oluşturuldu ('{row['name']}', mod: {mode}). İlk çalışma: {fmt(row['next_run'])} ({tz_name()})"


@tool(description="Kullanıcının zamanlanmış görevlerini listeler.", read_only=True)
async def schedule_list(ex: ToolExecution) -> str:
    rows = await ex.agent.ctx.scheduler.list(ex.user_id)
    if not rows:
        return "Zamanlanmış görev yok."
    out = []
    for r in rows:
        out.append(f"#{r['id']} {r['name']} | {r['cron'] or 'tek sefer'} | sonraki: {fmt(r['next_run'])} | "
                   f"{'açık' if r['enabled'] else 'kapalı'} | son durum: {r['last_status'] or '-'}")
    return "\n".join(out)


class DeleteArgs(BaseModel):
    id: int


@tool(description="Zamanlanmış görevi siler.")
async def schedule_delete(ex: ToolExecution, args: DeleteArgs) -> str:
    await ex.agent.ctx.scheduler.delete(args.id, ex.user_id)
    return f"Görev #{args.id} silindi."


async def apply(ctx, config) -> None:
    global TZ
    TZ = load_timezone(ctx.settings.scheduler.timezone)
    await ctx.db.executescript(SCHEMA)
    cols = {r["name"] for r in await ctx.db.fetchall("PRAGMA table_info(schedules)")}
    if "paths" not in cols:                                   # eski veritabanı: sütunu ekle
        await ctx.db.execute("ALTER TABLE schedules ADD COLUMN paths TEXT")
    scheduler = Scheduler(ctx)
    await ctx.provide("scheduler", scheduler)
    for t in (schedule_create, schedule_list, schedule_delete):
        add_tool(ctx, t)
    ctx.spawn(scheduler.loop(), name="scheduler-loop")
