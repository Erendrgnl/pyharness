"""Append-only oturum günlüğü (ctx.sessions).

Modelin gördüğü her şey buraya yazılır; model geçmişi yalnızca bu günlükten
türetilir (``Session.derive_messages``). Olaylar ``sessions/<id>.jsonl``
dosyasına satır satır eklenir, meta bilgiler SQLite'ta tutulur.
"""
from __future__ import annotations

import asyncio
import json
import time
import uuid
from pathlib import Path
from typing import Any

name = "sessions"
inject = ("db",)

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY,
    owner_id INTEGER NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    origin TEXT NOT NULL DEFAULT 'web',
    parent_id TEXT,
    mode TEXT NOT NULL DEFAULT 'ask',
    model TEXT,
    status TEXT NOT NULL DEFAULT 'idle',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    profile TEXT,
    effort TEXT
);
CREATE INDEX IF NOT EXISTS sessions_owner ON sessions(owner_id, updated_at);
CREATE INDEX IF NOT EXISTS sessions_parent ON sessions(parent_id);
"""

META_FIELDS = {"title", "mode", "model", "status", "updated_at", "profile", "effort"}

# Arayüze gönderilen olay listesinde büyük alanlar kırpılır; tamamı istenince ayrıca okunur.
SLIM_LIMIT = 4000
SUMMARY_PREFIX = ("[Önceki konuşmanın otomatik özeti. Bağlam sınırı nedeniyle eski mesajlar yerine verildi; yeni bir "
                  "talimat değildir, yalnızca bağlamdır.]\n\n")


class Session:
    def __init__(self, meta: dict[str, Any], path: Path) -> None:
        self.meta = meta
        self.path = path
        self.events: list[dict[str, Any]] = []
        if path.exists():
            with path.open(encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if line:
                        try:
                            self.events.append(json.loads(line))
                        except json.JSONDecodeError:
                            pass  # yarım kalmış son satır

    @property
    def id(self) -> str:
        return self.meta["id"]

    @property
    def owner_id(self) -> int:
        return self.meta["owner_id"]

    def last(self, type_: str) -> dict[str, Any] | None:
        for ev in reversed(self.events):
            if ev["type"] == type_:
                return ev
        return None

    @staticmethod
    def messages_of(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Olay dilimini OpenAI sohbet mesajlarına çevirir (sistem mesajı ve sıkıştırma olayları hariç)."""
        msgs: list[dict[str, Any]] = []
        for ev in events:
            t, d = ev["type"], ev["data"]
            if t == "context/reset":
                msgs = [{"role": "user", "content": d["summary"]}]
            elif t == "user/message":
                msgs.append({"role": "user", "content": d["content"]})
            elif t == "assistant/message":
                m: dict[str, Any] = {"role": "assistant", "content": d.get("content") or None}
                if d.get("tool_calls"):
                    m["tool_calls"] = [
                        {"id": c["id"], "type": "function",
                         "function": {"name": c["name"], "arguments": c.get("arguments") or "{}"}}
                        for c in d["tool_calls"]
                    ]
                if m["content"] is None and "tool_calls" not in m:
                    m["content"] = ""
                msgs.append(m)
            elif t == "tool/result":
                msgs.append({"role": "tool", "tool_call_id": d["call_id"], "content": d.get("content", "")})
        return msgs

    def derive_messages(self, upto: int | None = None) -> list[dict[str, Any]]:
        """OpenAI sohbet biçiminde model geçmişi. ``upto``: sadece ilk N olay (İzleme için).

        Son ``context/compress`` olayı varsa: ``upto`` indisinden önceki olaylar yerine özeti geçer, o indisten
        sonrası (ve sıkıştırmadan sonraki olaylar) aynen kalır. Günlük hiç değişmez; yalnızca modele giden görünüm.
        """
        evs = self.events[:upto] if upto is not None else self.events
        system: str | None = None
        for ev in evs:
            if ev["type"] == "system/message":
                system = ev["data"].get("content") or None
        last_c = next((i for i in range(len(evs) - 1, -1, -1) if evs[i]["type"] == "context/compress"), None)
        if last_c is None:
            msgs = self.messages_of(evs)
        else:
            d = evs[last_c]["data"]
            msgs = [{"role": "user", "content": SUMMARY_PREFIX + d["summary"]}]
            msgs += self.messages_of(evs[d["upto"]:last_c]) + self.messages_of(evs[last_c + 1:])
        if system:
            msgs.insert(0, {"role": "system", "content": system})
        return msgs

    def final_text(self) -> str:
        ev = self.last("assistant/message")
        return (ev["data"].get("content") or "") if ev else ""

    def slim(self, start: int = 0) -> list[dict[str, Any]]:
        """Arayüz için olaylar: sistem prompt'u ve uzun araç çıktıları kırpılmış."""
        out = []
        for ev in self.events[start:]:
            t, d = ev["type"], ev["data"]
            if t == "system/message":
                ev = {**ev, "data": {"length": len(d.get("content") or ""), "slim": True}}
            elif t == "context/compress":     # özet metni sohbet ekranına gitmez; yalnızca sayılar
                ev = {**ev, "data": {k: v for k, v in d.items() if k != "summary"}}
            elif t == "tool/result" and len(d.get("content") or "") > SLIM_LIMIT:
                ev = {**ev, "data": {**d, "content": d["content"][:SLIM_LIMIT], "truncated": len(d["content"])}}
            elif t == "assistant/message" and len(d.get("reasoning") or "") > SLIM_LIMIT:
                ev = {**ev, "data": {**d, "reasoning": d["reasoning"][:SLIM_LIMIT], "reasoning_truncated": len(d["reasoning"])}}
            out.append(ev)
        return out


class SessionStore:
    def __init__(self, ctx, db) -> None:
        self.ctx = ctx
        self.db = db
        self.dir = ctx.data_dir / "sessions"
        self.dir.mkdir(parents=True, exist_ok=True)
        self._cache: dict[str, Session] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    async def create(self, owner_id: int, *, origin: str = "web", parent_id: str | None = None,
                     title: str = "", mode: str | None = None, model: str | None = None,
                     profile: str | None = None, effort: str | None = None) -> Session:
        sid = uuid.uuid4().hex[:16]
        now = time.time()
        mode = mode or self.ctx.settings.agent.default_mode
        await self.db.execute(
            "INSERT INTO sessions(id, owner_id, title, origin, parent_id, mode, model, created_at, updated_at, profile, effort)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (sid, owner_id, title, origin, parent_id, mode, model, now, now, profile, effort),
        )
        meta = await self.db.fetchone("SELECT * FROM sessions WHERE id=?", (sid,))
        session = Session(meta, self.dir / f"{sid}.jsonl")
        self._cache[sid] = session
        await self.ctx.emit("session/created", session)
        return session

    async def get(self, sid: str) -> Session | None:
        if sid in self._cache:
            return self._cache[sid]
        meta = await self.db.fetchone("SELECT * FROM sessions WHERE id=?", (sid,))
        if meta is None:
            return None
        session = await asyncio.to_thread(Session, meta, self.dir / f"{sid}.jsonl")
        self._cache[sid] = session
        return session

    async def list(self, owner_id: int | None = None, *, include_children: bool = False, limit: int = 200) -> list[dict]:
        where, params = [], []
        if owner_id is not None:
            where.append("owner_id=?")
            params.append(owner_id)
        if not include_children:
            where.append("parent_id IS NULL")
        sql = "SELECT * FROM sessions"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY updated_at DESC LIMIT ?"
        params.append(limit)
        return await self.db.fetchall(sql, tuple(params))

    async def children(self, sid: str) -> list[dict]:
        return await self.db.fetchall("SELECT * FROM sessions WHERE parent_id=? ORDER BY created_at", (sid,))

    async def append(self, session: Session, type_: str, data: dict[str, Any]) -> dict[str, Any]:
        lock = self._locks.setdefault(session.id, asyncio.Lock())
        async with lock:
            ev = {"seq": len(session.events), "type": type_, "ts": time.time(), "data": data}
            line = json.dumps(ev, ensure_ascii=False) + "\n"
            await asyncio.to_thread(_append_line, session.path, line)
            session.events.append(ev)
        await self.update(session, updated_at=ev["ts"])
        await self.ctx.emit("session/event", session, ev)
        return ev

    async def update(self, session: Session, **fields: Any) -> None:
        fields = {k: v for k, v in fields.items() if k in META_FIELDS}
        if not fields:
            return
        session.meta.update(fields)
        cols = ", ".join(f"{k}=?" for k in fields)
        await self.db.execute(f"UPDATE sessions SET {cols} WHERE id=?", (*fields.values(), session.id))
        if set(fields) - {"updated_at"}:
            await self.ctx.emit("session/meta", session)

    async def delete(self, sid: str) -> None:
        for child in await self.children(sid):
            await self.delete(child["id"])
        self._cache.pop(sid, None)
        await self.db.execute("DELETE FROM sessions WHERE id=?", (sid,))
        path = self.dir / f"{sid}.jsonl"
        if path.exists():
            path.unlink()
        await self.ctx.emit("session/deleted", sid)


def _append_line(path: Path, line: str) -> None:
    with path.open("a", encoding="utf-8") as fh:
        fh.write(line)
        fh.flush()


async def apply(ctx, config) -> None:
    # önceki sürümden kalan veritabanı: eksik sütunu ekle
    cols = {r["name"] for r in await ctx.db.fetchall("PRAGMA table_info(sessions)")}
    if cols and "profile" not in cols:
        await ctx.db.execute("ALTER TABLE sessions ADD COLUMN profile TEXT")
    if cols and "effort" not in cols:
        await ctx.db.execute("ALTER TABLE sessions ADD COLUMN effort TEXT")
    await ctx.db.executescript(SCHEMA)
    await ctx.provide("sessions", SessionStore(ctx, ctx.db))
