"""Projeler (ctx.projects): bir orkestratör ajan işi görevlere böler, alt ajanlar paralel çalıştırır.

Akış
----
1. Kullanıcı bir proje oluşturur: ad + istem (ne yapılacağı, hangi ajanların kullanılacağı).
2. Proje başlayınca bir **orkestratör** oturumu açılır. Orkestratör işi kendisi yapmaz; yalnızca okuma araçları ve
   üç proje aracı görür:

   - ``project_plan``    : görevleri tanımlar (anahtar, başlık, açıklama, ajan, bağımlılıklar)
   - ``project_run``     : bekleyen görevleri bağımlılık sırasına göre, ``max_parallel`` sınırıyla paralel çalıştırır
                           ve sonuçlar gelene kadar bekler
   - ``project_finish``  : projeyi özetleyip bitirir

   Orkestratör sonuçları değerlendirip yeni görev ekleyebilir ve ``project_run``'ı tekrar çağırabilir.
3. Her görev kendi alt ajan oturumunda çalışır (tanımlı alt ajan profili ya da genel ajan). Bağımlı olduğu
   görevlerin sonuçları görev istemine eklenir.
4. Her model çağrısının token kullanımı göreve ve projeye yazılır; olaylar bir zaman çizelgesi olarak saklanır ve
   arayüze anlık bildirilir (``{"t": "project", "pid": ...}``).

Güvenlik: bütün RPC'ler yalnızca proje sahibine açıktır. Görev ajanları kullanıcının çalışma dizininde ve proje izin
modunda (``auto``, ``ask``, ``read-only``) çalışır. ``ask`` modunda onay kartları proje sayfasında görünür.
"""
from __future__ import annotations

import asyncio
import json
import re
import time
import uuid
from typing import Any, Literal

from pydantic import BaseModel, Field

from harness.plugins.tools import ToolExecution, ToolResult, add_tool, tool

name = "projects"
inject = ("agents", "tools", "db", "sessions", "system_prompt", "llm", "gateway", "subagents", "workspace")

SCHEMA = """
CREATE TABLE IF NOT EXISTS projects (
    id TEXT PRIMARY KEY,
    owner_id INTEGER NOT NULL,
    name TEXT NOT NULL,
    prompt TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'draft',
    mode TEXT NOT NULL DEFAULT 'auto',
    model TEXT,
    max_parallel INTEGER NOT NULL DEFAULT 3,
    agents TEXT,
    orchestrator_sid TEXT,
    summary TEXT,
    error TEXT,
    tokens_in INTEGER NOT NULL DEFAULT 0,
    tokens_out INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL,
    started_at REAL,
    finished_at REAL,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS project_tasks (
    project_id TEXT NOT NULL,
    key TEXT NOT NULL,
    title TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    agent TEXT,
    depends_on TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'pending',
    session_id TEXT,
    result TEXT,
    error TEXT,
    tokens_in INTEGER NOT NULL DEFAULT 0,
    tokens_out INTEGER NOT NULL DEFAULT 0,
    seq INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL,
    started_at REAL,
    finished_at REAL,
    PRIMARY KEY (project_id, key)
);
CREATE TABLE IF NOT EXISTS project_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id TEXT NOT NULL,
    ts REAL NOT NULL,
    kind TEXT NOT NULL,
    task_key TEXT,
    data TEXT
);
CREATE INDEX IF NOT EXISTS idx_project_events ON project_events(project_id, id);
"""

KEY_RX = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
ORCH_TOOLS = {"read_file", "list_dir", "find_files", "grep", "skill_list", "skill_read",
              "project_plan", "project_run", "project_finish"}
PROJECT_TOOLS = {"project_plan", "project_run", "project_finish"}
TERMINAL = ("done", "partial", "failed", "cancelled")
RESULT_LIMIT = 800            # arayüze giden görev sonucu
FEED_LIMIT = 1500             # orkestratöre dönen görev sonucu
DEP_LIMIT = 3000              # bağımlı göreve aktarılan sonuç


class Config(BaseModel):
    task_timeout_s: int = Field(1800, ge=10, description="Tek bir görevin en uzun süresi")
    max_tasks: int = Field(40, ge=1, description="Bir projedeki en fazla görev")
    max_parallel_limit: int = Field(8, ge=1, description="Kullanıcının seçebileceği en yüksek paralellik")


def _j(v: Any) -> str:
    return json.dumps(v, ensure_ascii=False)


def _auto_status(tasks) -> str:
    """Orkestratör ``project_finish`` çağırmadan normal bittiğinde proje durumu.

    Hiç görev açılmadıysa iş orkestratörün kendisindedir ve başarıyla bittiği varsayılır."""
    tasks = list(tasks)
    if not tasks:
        return "done"
    ok = any(t["status"] == "done" for t in tasks)
    bad = any(t["status"] in ("failed", "skipped", "cancelled") for t in tasks)
    return "failed" if not ok else ("partial" if bad else "done")


class Runtime:
    """Çalışan bir projenin bellek durumu."""

    def __init__(self, project: dict[str, Any], orchestrator, tasks: dict[str, dict[str, Any]]) -> None:
        self.project = project
        self.orch = orchestrator
        self.tasks = tasks
        self.sem = asyncio.Semaphore(project["max_parallel"])
        self.run_lock = asyncio.Lock()
        self.inflight: dict[str, asyncio.Task] = {}
        self.sessions: dict[str, str | None] = {orchestrator.id: None}   # oturum → görev anahtarı (None: orkestratör)
        self.cancelled = False
        self.finished = False
        self.main: asyncio.Task | None = None


class Projects:
    def __init__(self, ctx, config: Config) -> None:
        self.ctx = ctx
        self.db = ctx.db
        self.cfg = config
        self.runs: dict[str, Runtime] = {}
        self._notify_handles: dict[str, asyncio.TimerHandle] = {}

    # ------------------------------------------------------------------ bildirim
    def notify(self, owner_id: int, pid: str) -> None:
        if pid in self._notify_handles:
            return
        loop = asyncio.get_running_loop()

        def fire() -> None:
            self._notify_handles.pop(pid, None)
            self.ctx.gateway.to_user(owner_id, {"t": "project", "pid": pid})

        self._notify_handles[pid] = loop.call_later(0.12, fire)

    async def event(self, pid: str, kind: str, task_key: str | None = None, data: dict[str, Any] | None = None) -> None:
        await self.db.execute("INSERT INTO project_events(project_id,ts,kind,task_key,data) VALUES(?,?,?,?,?)",
                              (pid, time.time(), kind, task_key, _j(data or {})))

    # ------------------------------------------------------------------ okuma
    async def row(self, owner_id: int, pid: str) -> dict[str, Any]:
        r = await self.db.fetchone("SELECT * FROM projects WHERE id=? AND owner_id=?", (pid, owner_id))
        if r is None:
            raise ValueError("proje bulunamadı")
        r["agents"] = json.loads(r["agents"]) if r["agents"] else None
        return r

    @staticmethod
    def _task_out(t: dict[str, Any], full: bool = False) -> dict[str, Any]:
        t = dict(t)
        t["depends_on"] = json.loads(t["depends_on"]) if isinstance(t["depends_on"], str) else t["depends_on"]
        if not full and t.get("result") and len(t["result"]) > RESULT_LIMIT:
            t["result_truncated"] = len(t["result"])
            t["result"] = t["result"][:RESULT_LIMIT]
        return t

    async def list(self, owner_id: int) -> list[dict[str, Any]]:
        rows = await self.db.fetchall("SELECT * FROM projects WHERE owner_id=? ORDER BY updated_at DESC", (owner_id,))
        stats = {r["project_id"]: r for r in await self.db.fetchall(
            "SELECT project_id, COUNT(*) AS total, SUM(status='done') AS done, SUM(status='running') AS running,"
            " SUM(status IN ('failed','skipped')) AS failed FROM project_tasks GROUP BY project_id")}
        agent_rows = await self.db.fetchall("SELECT DISTINCT project_id, agent FROM project_tasks")
        agents: dict[str, list[str]] = {}
        for r in agent_rows:
            agents.setdefault(r["project_id"], []).append(r["agent"] or "genel")
        out = []
        for r in rows:
            r["agents"] = json.loads(r["agents"]) if r["agents"] else None
            st = stats.get(r["id"]) or {}
            r["tasks_total"], r["tasks_done"] = st.get("total", 0), st.get("done") or 0
            r["tasks_running"], r["tasks_failed"] = st.get("running") or 0, st.get("failed") or 0
            r["used_agents"] = sorted(agents.get(r["id"], []))
            out.append(r)
        return out

    async def get(self, owner_id: int, pid: str) -> dict[str, Any]:
        project = await self.row(owner_id, pid)
        tasks = await self.db.fetchall("SELECT * FROM project_tasks WHERE project_id=? ORDER BY seq", (pid,))
        events = await self.db.fetchall("SELECT * FROM (SELECT * FROM project_events WHERE project_id=? ORDER BY id DESC"
                                        " LIMIT 400) ORDER BY id", (pid,))
        series, total_in, total_out = [], 0, 0
        usage = await self.db.fetchall("SELECT ts, data FROM project_events WHERE project_id=? AND kind='usage' ORDER BY id",
                                       (pid,))
        for u in usage:
            d = json.loads(u["data"])
            total_in += d.get("i", 0)
            total_out += d.get("o", 0)
            series.append([round(u["ts"], 2), total_in, total_out])
        if len(series) > 300:                                    # seyrelt: çizim için yeterli
            step = len(series) / 300
            series = [series[int(i * step)] for i in range(300)] + [series[-1]]
        for e in events:
            e["data"] = json.loads(e["data"]) if e["data"] else {}
        profiles = [{"name": p["name"], "description": p["description"], "model": p["model"]}
                    for p in self.ctx.subagents.list(owner_id)]
        run = self.runs.get(pid)
        return {"project": project, "tasks": [self._task_out(t) for t in tasks],
                "events": [e for e in events if e["kind"] != "usage"], "series": series, "profiles": profiles,
                "live": run is not None and not run.finished, "now": time.time()}

    async def task_full(self, owner_id: int, pid: str, key: str) -> dict[str, Any]:
        await self.row(owner_id, pid)
        t = await self.db.fetchone("SELECT * FROM project_tasks WHERE project_id=? AND key=?", (pid, key))
        if t is None:
            raise ValueError("görev bulunamadı")
        return self._task_out(t, full=True)

    # ------------------------------------------------------------------ oluşturma / yaşam döngüsü
    def approval_gap(self, mode: str, model: str | None) -> str | None:
        """'auto' modlu projede onay köprüsüne düşecek bir Claude Code modeli varsa açıklaması.

        Proje oturumları etkileşimsizdir; ``allow_bypass`` kapalı Claude Code sağlayıcısı "auto" modu
        ``acceptEdits`` + onay köprüsüyle çalıştırır ve köprü onay gerektiren her komutu (ör. python) reddeder."""
        if mode != "auto":
            return None
        try:
            adapter, _ = self.ctx.llm.resolve(model)
        except Exception:
            return None
        p = adapter.provider
        if p.api != "claudecode" or (p.allow_bypass and not p.restricted):
            return None
        why = "restricted açık" if p.restricted else "allow_bypass kapalı"
        return (f"'{p.id}' Claude Code sağlayıcısında {why}: 'auto' modlu projede onay gerektiren komutlar (ör. python "
                "çalıştırma) reddedilir. config.yaml'da sağlayıcıya allow_bypass: true ekleyip sunucuyu yeniden başlatın "
                "ya da projeyi 'ask' modunda çalıştırın.")

    def check_runnable(self, owner_id: int, mode: str, model: str | None, agents: list[str] | None) -> None:
        """Projenin orkestratör modeli ve (beyaz listedeki) ajan modelleri bu modda çalışabilir mi; değilse ValueError."""
        gap = self.approval_gap(mode, model)
        if gap:
            raise ValueError(f"orkestratör modeli: {gap}")
        if agents:
            for p in self.ctx.subagents.list(owner_id):
                if p["name"] in agents and p.get("model"):
                    gap = self.approval_gap(mode, p["model"])
                    if gap:
                        raise ValueError(f"'{p['name']}' ajanının modeli: {gap}")

    async def create(self, owner_id: int, *, name_: str, prompt: str, model: str | None, mode: str,
                     max_parallel: int, agents: list[str] | None) -> dict[str, Any]:
        name_, prompt = name_.strip(), prompt.strip()
        if not name_ or not prompt:
            raise ValueError("ad ve istem gerekli")
        if mode not in ("auto", "ask", "read-only"):
            raise ValueError("mod auto, ask ya da read-only olmalı")
        if model:
            self.ctx.llm.resolve(model)
        max_parallel = max(1, min(int(max_parallel), self.cfg.max_parallel_limit))
        if agents is not None:
            known = {p["name"] for p in self.ctx.subagents.list(owner_id)}
            unknown = [a for a in agents if a not in known]
            if unknown:
                raise ValueError(f"tanımlı alt ajan bulunamadı: {', '.join(unknown)}")
        pid, now = uuid.uuid4().hex[:10], time.time()
        await self.db.execute(
            "INSERT INTO projects(id,owner_id,name,prompt,status,mode,model,max_parallel,agents,created_at,updated_at)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (pid, owner_id, name_[:120], prompt, "draft", mode, model or None, max_parallel,
             _j(agents) if agents else None, now, now))
        await self.event(pid, "project", None, {"op": "created"})
        self.notify(owner_id, pid)
        return await self.row(owner_id, pid)

    async def start(self, owner_id: int, pid: str) -> dict[str, Any]:
        project = await self.row(owner_id, pid)
        if pid in self.runs and not self.runs[pid].finished:
            raise ValueError("proje zaten çalışıyor")
        if project["status"] == "done":
            raise ValueError("tamamlanmış proje yeniden başlatılamaz; yeni bir proje oluşturun")
        self.check_runnable(owner_id, project["mode"], project["model"], project["agents"])
        # yeniden başlatma: önceki görevler ve olaylar temizlenir
        await self.db.execute("DELETE FROM project_tasks WHERE project_id=?", (pid,))
        await self.db.execute("DELETE FROM project_events WHERE project_id=?", (pid,))
        if project.get("orchestrator_sid"):
            await self.ctx.sessions.delete(project["orchestrator_sid"])
        orch = await self.ctx.agents.create(owner_id, origin="project", mode=project["mode"],
                                            model=project["model"] or None, title=f"[proje] {project['name']}"[:60])
        orch.interactive = project["mode"] == "ask"
        orch.allowed_tools = set(ORCH_TOOLS)
        orch.denied_tools = {"spawn_agents"}        # "Tanımlı alt ajanlar" bölümü de gizlenir; ajan listesini proje bölümü verir
        orch.project_id = pid
        now = time.time()
        await self.db.execute("UPDATE projects SET status='running', orchestrator_sid=?, summary=NULL, error=NULL,"
                              " tokens_in=0, tokens_out=0, started_at=?, finished_at=NULL, updated_at=? WHERE id=?",
                              (orch.id, now, now, pid))
        project.update(status="running", orchestrator_sid=orch.id)
        rt = Runtime(project, orch, {})
        self.runs[pid] = rt
        await self.event(pid, "project", None, {"op": "started"})
        self.notify(owner_id, pid)
        rt.main = asyncio.create_task(self._drive(rt), name=f"project-{pid}")
        return await self.row(owner_id, pid)

    async def _drive(self, rt: Runtime) -> None:
        pid, owner = rt.project["id"], rt.project["owner_id"]
        try:
            res = await rt.orch.run(rt.project["prompt"], source="user", timeout=None)
            if rt.finished:
                return
            if res["status"] == "stop":
                await self._finish(rt, _auto_status(rt.tasks.values()), res.get("output") or "", None)
            else:
                await self._finish(rt, "failed", res.get("output") or "", res.get("error") or f"orkestratör: {res['status']}")
        except asyncio.CancelledError:
            if not rt.finished:
                await self._finish(rt, "cancelled", "", None)
            raise
        except Exception as exc:  # beklenmeyen hata: proje başarısız olarak kapanır
            await self._finish(rt, "failed", "", f"{type(exc).__name__}: {exc}")

    async def _finish(self, rt: Runtime, status: str, summary: str, error: str | None) -> None:
        if rt.finished:
            return
        rt.finished = True
        pid, owner = rt.project["id"], rt.project["owner_id"]
        for t in rt.tasks.values():
            if t["status"] in ("pending", "running"):
                await self.save_task(rt, t, status="cancelled", finished_at=time.time())
        await self._write_status(owner, pid, status, summary, error)

    async def _write_status(self, owner: int, pid: str, status: str, summary: str, error: str | None,
                            followup: bool = False) -> None:
        now = time.time()
        await self.db.execute("UPDATE projects SET status=?, summary=?, error=?, finished_at=?, updated_at=? WHERE id=?",
                              (status, summary[:20000] or None, error, now, now, pid))
        data: dict[str, Any] = {"op": status, "error": error}
        if followup:
            data["followup"] = True
        await self.event(pid, "project", None, data)
        self.notify(owner, pid)

    async def on_turn_end(self, agent, finish: str) -> None:
        """Proje bittikten sonra orkestratör oturumunda çalışan turlar proje durumunu günceller.

        İlk çalıştırmanın sonucunu ``_drive`` yazar; burada yalnızca sonradan (sohbetten) gelen turlar ele alınır.
        Tur ``project_finish`` çağırdıysa karar o araçta verilmiştir."""
        if agent.parent is not None or agent.session.meta.get("origin") != "project":
            return
        if getattr(agent, "project_finish_called", False):
            agent.project_finish_called = False
            return
        if finish != "stop":
            return
        row = await self.db.fetchone("SELECT id, owner_id FROM projects WHERE orchestrator_sid=?", (agent.id,))
        if row is None:
            return
        rt = self.runs.get(row["id"])
        if rt is not None and not rt.finished:
            return
        tasks = await self.db.fetchall("SELECT status FROM project_tasks WHERE project_id=?", (row["id"],))
        await self._write_status(row["owner_id"], row["id"], _auto_status(tasks), agent.session.final_text() or "",
                                 None, followup=True)

    async def cancel(self, owner_id: int, pid: str) -> None:
        await self.row(owner_id, pid)
        rt = self.runs.get(pid)
        if rt is None or rt.finished:
            raise ValueError("proje çalışmıyor")
        rt.cancelled = True
        await self._finish(rt, "cancelled", "", None)
        await rt.orch.cancel()

    async def delete(self, owner_id: int, pid: str) -> None:
        project = await self.row(owner_id, pid)
        rt = self.runs.get(pid)
        if rt is not None and not rt.finished:
            await self.cancel(owner_id, pid)
        self.runs.pop(pid, None)
        await self.db.execute("DELETE FROM project_tasks WHERE project_id=?", (pid,))
        await self.db.execute("DELETE FROM project_events WHERE project_id=?", (pid,))
        await self.db.execute("DELETE FROM projects WHERE id=?", (pid,))
        if project.get("orchestrator_sid"):
            await self.ctx.sessions.delete(project["orchestrator_sid"])
        self.notify(owner_id, pid)

    async def message(self, owner_id: int, pid: str, text: str) -> None:
        await self.row(owner_id, pid)
        rt = self.runs.get(pid)
        if rt is None or rt.finished:
            raise ValueError("proje çalışmıyor")
        rt.orch.followup(text.strip(), source="user")
        await self.event(pid, "note", None, {"who": "user", "text": text.strip()[:600]})
        self.notify(owner_id, pid)

    # ------------------------------------------------------------------ görevler
    async def save_task(self, rt: Runtime, t: dict[str, Any], **fields: Any) -> None:
        t.update(fields)
        cols = ", ".join(f"{k}=?" for k in fields)
        await self.db.execute(f"UPDATE project_tasks SET {cols} WHERE project_id=? AND key=?",
                              (*fields.values(), rt.project["id"], t["key"]))
        await self.db.execute("UPDATE projects SET updated_at=? WHERE id=?", (time.time(), rt.project["id"]))
        self.notify(rt.project["owner_id"], rt.project["id"])

    def allowed_agents(self, rt: Runtime) -> list[dict[str, Any]]:
        profiles = self.ctx.subagents.list(rt.project["owner_id"])
        wl = rt.project["agents"]
        return [p for p in profiles if wl is None or p["name"] in wl]

    async def plan(self, rt: Runtime, items: list["PlanTask"]) -> str:
        if rt.finished:
            raise RuntimeError("proje bitti")
        if len(rt.tasks) + len(items) > self.cfg.max_tasks:
            raise ValueError(f"bir projede en fazla {self.cfg.max_tasks} görev olabilir")
        allowed = {p["name"] for p in self.allowed_agents(rt)}
        new_keys: dict[str, PlanTask] = {}
        for it in items:
            key = it.key.strip().lower()
            if not KEY_RX.match(key):
                raise ValueError(f"görev anahtarı geçersiz: '{it.key}' (küçük harf, rakam, - ve _; en fazla 32 karakter)")
            if key in rt.tasks or key in new_keys:
                raise ValueError(f"görev anahtarı zaten var: {key}")
            if it.agent and it.agent not in allowed:
                names = ", ".join(sorted(allowed)) or "yok"
                raise ValueError(f"'{it.agent}' bu projede kullanılabilir bir ajan değil (kullanılabilir: {names}; "
                                 f"genel ajan için agent alanını boş bırak)")
            if not it.description.strip():
                raise ValueError(f"'{key}' görevinin açıklaması boş")
            new_keys[key] = it
        graph = {k: [d.strip().lower() for d in it.depends_on] for k, it in new_keys.items()}
        graph.update({k: json.loads(t["depends_on"]) if isinstance(t["depends_on"], str) else t["depends_on"]
                      for k, t in rt.tasks.items()})
        for k, deps in graph.items():
            for d in deps:
                if d not in graph:
                    raise ValueError(f"'{k}' görevi bilinmeyen göreve bağlı: {d}")
                if d == k:
                    raise ValueError(f"'{k}' görevi kendine bağlı olamaz")
        # döngü denetimi (Kahn)
        indeg = {k: len(v) for k, v in graph.items()}
        ready = [k for k, n in indeg.items() if n == 0]
        seen = 0
        while ready:
            cur = ready.pop()
            seen += 1
            for k, deps in graph.items():
                if cur in deps:
                    indeg[k] -= 1
                    if indeg[k] == 0:
                        ready.append(k)
        if seen != len(graph):
            raise ValueError("görev bağımlılıkları döngü oluşturuyor")
        pid, now = rt.project["id"], time.time()
        for key, it in new_keys.items():
            t = {"project_id": pid, "key": key, "title": it.title.strip()[:160], "description": it.description.strip(),
                 "agent": it.agent or None, "depends_on": _j(graph[key]), "status": "pending", "session_id": None,
                 "result": None, "error": None, "tokens_in": 0, "tokens_out": 0, "seq": len(rt.tasks) + 1,
                 "created_at": now, "started_at": None, "finished_at": None}
            await self.db.execute(
                "INSERT INTO project_tasks(project_id,key,title,description,agent,depends_on,status,seq,created_at)"
                " VALUES(?,?,?,?,?,?,?,?,?)",
                (pid, key, t["title"], t["description"], t["agent"], t["depends_on"], "pending", t["seq"], now))
            rt.tasks[key] = t
        await self.event(pid, "plan", None, {"tasks": [{"key": k, "title": rt.tasks[k]["title"], "agent": rt.tasks[k]["agent"],
                                                          "depends_on": graph[k]} for k in new_keys]})
        await self.db.execute("UPDATE projects SET updated_at=? WHERE id=?", (now, pid))
        self.notify(rt.project["owner_id"], pid)
        return f"{len(new_keys)} görev eklendi: " + ", ".join(new_keys) + ". Çalıştırmak için project_run çağır."

    def _deps(self, rt: Runtime, t: dict[str, Any]) -> list[dict[str, Any]]:
        raw = json.loads(t["depends_on"]) if isinstance(t["depends_on"], str) else t["depends_on"]
        return [rt.tasks[d] for d in raw]

    async def run_pending(self, rt: Runtime) -> str:
        """Bekleyen görevleri bağımlılık sırasıyla, paralel çalıştırır; hepsi bitince özet döndürür."""
        async with rt.run_lock:
            started_keys: list[str] = []
            while not rt.finished:
                changed = False
                for t in rt.tasks.values():
                    if t["status"] == "pending" and any(d["status"] in ("failed", "skipped", "cancelled")
                                                       for d in self._deps(rt, t)):
                        await self.save_task(rt, t, status="skipped", finished_at=time.time(),
                                             error="bağımlı olduğu görev tamamlanamadı")
                        await self.event(rt.project["id"], "task_skipped", t["key"], {})
                        changed = True
                ready = [t for t in rt.tasks.values() if t["status"] == "pending" and t["key"] not in rt.inflight
                         and all(d["status"] == "done" for d in self._deps(rt, t))]
                for t in ready:
                    rt.inflight[t["key"]] = asyncio.create_task(self._run_task(rt, t), name=f"ptask-{t['key']}")
                    started_keys.append(t["key"])
                if not rt.inflight:
                    if changed:
                        continue
                    break
                try:
                    await asyncio.wait(list(rt.inflight.values()), return_when=asyncio.FIRST_COMPLETED)
                except asyncio.CancelledError:
                    for fut in list(rt.inflight.values()):
                        fut.cancel()
                    await asyncio.gather(*rt.inflight.values(), return_exceptions=True)
                    raise
                for key in [k for k, f in rt.inflight.items() if f.done()]:
                    fut = rt.inflight.pop(key)
                    if not fut.cancelled() and fut.exception():
                        await self.save_task(rt, rt.tasks[key], status="failed", finished_at=time.time(),
                                             error=f"{type(fut.exception()).__name__}: {fut.exception()}")
            return self.digest(rt, started_keys)

    def digest(self, rt: Runtime, keys: list[str]) -> str:
        done = sum(1 for k in keys if rt.tasks[k]["status"] == "done")
        parts = [f"Çalıştırma bitti: {len(keys)} görev ({done} tamam, {len(keys) - done} tamamlanamadı). "
                 f"Proje toplamı: girdi {rt.project.get('_in', 0)}, çıktı {rt.project.get('_out', 0)} token."]
        for k in keys:
            t = rt.tasks[k]
            body = (t["result"] or t["error"] or "(yanıt yok)")
            if len(body) > FEED_LIMIT:
                body = body[:FEED_LIMIT] + f"\n... [{len(body) - FEED_LIMIT} karakter kesildi]"
            parts.append(f"## {k} — {t['title']} [{t['status']}]" + (f" (ajan: {t['agent']})" if t["agent"] else "") + f"\n{body}")
        pending = [k for k, t in rt.tasks.items() if t["status"] == "pending"]
        if pending:
            parts.append("Hâlâ bekleyen: " + ", ".join(pending))
        return "\n\n".join(parts)

    def _task_prompt(self, rt: Runtime, t: dict[str, Any]) -> str:
        deps = self._deps(rt, t)
        dep_text = ""
        if deps:
            dep_text = "\n\nBağımlı olduğun görevlerin sonuçları:\n" + "\n\n".join(
                f"### {d['key']} — {d['title']}\n{(d['result'] or '')[:DEP_LIMIT]}" for d in deps)
        return (
            f"Proje görevi: sen '{rt.project['name']}' projesinde çalışan bir alt ajansın; orkestratör sana aşağıdaki "
            "görevi verdi. Görevi bağımsız tamamla ve sonunda bulgularını, ürettiğin dosyaların yollarını özetleyen tek "
            "bir nihai yanıt yaz; bu yanıt orkestratöre ve bağımlı görevlere iletilir.\n\n"
            f"Proje hedefi: {rt.project['prompt'][:1500]}\n\n"
            f"Görev ({t['key']}): {t['title']}\n{t['description']}"
            f"{dep_text}\n\n"
            "Not: aynı çalışma dizininde başka ajanlar paralel çalışıyor. Dosyaları `projeler/"
            f"{rt.project['id']}/` altına yaz ve yalnızca kendi görevinin dosyalarını değiştir."
        )

    async def _run_task(self, rt: Runtime, t: dict[str, Any]) -> None:
        pid = rt.project["id"]
        async with rt.sem:
            if rt.finished:
                return
            owner = rt.project["owner_id"]
            prof = self.ctx.subagents.get(owner, t["agent"]) if t["agent"] else None
            child = None
            gap = self.approval_gap(rt.orch.mode, (prof or {}).get("model") or rt.orch.model)
            if gap:      # görev yarıda reddedilmek yerine hemen, nedeniyle birlikte başarısız olur
                await self.save_task(rt, t, status="failed", finished_at=time.time(), error=gap)
                await self.event(pid, "task_failed", t["key"], {"error": gap})
                return
            try:
                title = f"{t['agent'] or 'genel'}: {t['title']}"[:60]
                child = await self.ctx.agents.create(owner, origin="subagent", parent=rt.orch, title=title,
                                                     profile=t["agent"], model=(prof or {}).get("model") or rt.orch.model)
                self.ctx.subagents._inherit(child, rt.orch)
                # orkestratörün kısıtlı araç listesi görevlere geçmez: profil araçları ya da tüm araçlar
                child.inherit_tool_limit = False
                child.allowed_tools = set(prof["tools"]) if prof and prof["tools"] is not None else None
                child.denied_tools = set(PROJECT_TOOLS)
                if child.depth >= self.ctx.settings.agent.max_subagent_depth:
                    child.denied_tools.add("spawn_agents")
                child.project_id = pid
                rt.sessions[child.id] = t["key"]
                await self.save_task(rt, t, status="running", session_id=child.id, started_at=time.time())
                await self.event(pid, "task_start", t["key"], {"agent": t["agent"], "session_id": child.id})
                res = await child.run(self._task_prompt(rt, t), source="parent", timeout=self.cfg.task_timeout_s)
                if res["status"] == "timeout":
                    await child.cancel()
                if res["status"] == "stop":
                    await self.save_task(rt, t, status="done", result=res["output"] or "(yanıt yok)",
                                         finished_at=time.time())
                    await self.event(pid, "task_done", t["key"], {})
                else:
                    err = res.get("error") or {"timeout": "görev zaman aşımına uğradı"}.get(res["status"], res["status"])
                    await self.save_task(rt, t, status="failed", result=res["output"] or None, error=str(err),
                                         finished_at=time.time())
                    await self.event(pid, "task_failed", t["key"], {"error": str(err)})
            except asyncio.CancelledError:
                if child is not None:
                    await child.cancel()
                if t["status"] == "running":
                    await self.save_task(rt, t, status="cancelled", finished_at=time.time())
                raise
            except Exception as exc:
                await self.save_task(rt, t, status="failed", finished_at=time.time(), error=f"{type(exc).__name__}: {exc}")
                await self.event(pid, "task_failed", t["key"], {"error": str(exc)})

    # ------------------------------------------------------------------ token ve orkestratör notları
    def runtime_of(self, agent) -> tuple[Runtime, str | None] | None:
        """Ajanın (ya da ebeveyn zincirindeki bir ajanın) bağlı olduğu proje ve görev anahtarı."""
        cur = agent
        while cur is not None:
            for rt in self.runs.values():
                if cur.id in rt.sessions:
                    return rt, rt.sessions[cur.id]
            cur = cur.parent
        return None

    async def on_session_event(self, session, ev: dict[str, Any]) -> None:
        if ev["type"] != "assistant/message":
            return
        agent = self.ctx.agents.get(session.id)
        if agent is None:
            return
        hit = self.runtime_of(agent)
        if hit is None:
            return
        rt, key = hit
        d = ev["data"]
        usage = d.get("usage") or {}
        tin, tout = int(usage.get("prompt_tokens") or 0), int(usage.get("completion_tokens") or 0)
        pid = rt.project["id"]
        if tin or tout:
            rt.project["_in"] = rt.project.get("_in", 0) + tin
            rt.project["_out"] = rt.project.get("_out", 0) + tout
            await self.db.execute("UPDATE projects SET tokens_in=tokens_in+?, tokens_out=tokens_out+?, updated_at=? WHERE id=?",
                                  (tin, tout, time.time(), pid))
            if key is not None:
                t = rt.tasks[key]
                t["tokens_in"] += tin
                t["tokens_out"] += tout
                await self.db.execute("UPDATE project_tasks SET tokens_in=tokens_in+?, tokens_out=tokens_out+? WHERE project_id=? AND key=?",
                                      (tin, tout, pid, key))
            await self.event(pid, "usage", key, {"i": tin, "o": tout})
        if key is None and agent.id == rt.orch.id and (d.get("content") or "").strip():
            await self.event(pid, "note", None, {"who": "orchestrator", "text": d["content"].strip()[:600]})
        self.notify(rt.project["owner_id"], pid)


# ------------------------------------------------------------------ orkestratör araçları
class PlanTask(BaseModel):
    key: str = Field(description="Kısa kimlik: küçük harf, rakam, - ve _ (örn. arastirma, rapor-yaz); en fazla 32 karakter")
    title: str = Field(description="Kısa görev başlığı")
    description: str = Field(description="Alt ajana verilecek, kendi içinde eksiksiz görev tanımı (hedef, girdiler, beklenen çıktı)")
    agent: str | None = Field(None, description="Tanımlı alt ajanın adı; boşsa genel amaçlı ajan")
    depends_on: list[str] = Field(default_factory=list, description="Bu görevden önce bitmesi gereken görev anahtarları; "
                                                                    "boşsa hemen (diğerleriyle paralel) başlar")


class PlanArgs(BaseModel):
    tasks: list[PlanTask] = Field(min_length=1, max_length=20)


class FinishArgs(BaseModel):
    summary: str = Field(description="Projenin sonucunu özetleyen nihai rapor (üretilen dosyalar dahil)")
    status: Literal["done", "failed"] = Field("done", description="Hedefe ulaşıldıysa done, ulaşılamadıysa failed")


def _runtime(ex: ToolExecution) -> tuple[Projects, Runtime]:
    svc: Projects = ex.agent.ctx.projects
    rt = svc.runs.get(getattr(ex.agent, "project_id", None) or "")
    if rt is None or rt.orch is not ex.agent:
        raise PermissionError("bu araç yalnızca proje orkestratörü içindir")
    return svc, rt


@tool(description="Projenin görevlerini tanımlar (birden çok kez çağrılabilir; her çağrı yeni görev ekler). Her görev bir alt "
                  "ajana gider; depends_on boş olanlar paralel çalışır, bağımlı olanlar öncekiler bitince başlar. "
                  "Sonra project_run ile çalıştır.", read_only=True)
async def project_plan(ex: ToolExecution, args: PlanArgs) -> str:
    svc, rt = _runtime(ex)
    return await svc.plan(rt, args.tasks)


@tool(description="Bekleyen bütün görevleri bağımlılık sırasına göre ve paralel çalıştırır; hepsi bitene kadar bekler ve "
                  "görev sonuçlarını döndürür. Sonuçları değerlendirip gerekirse yeni görev ekleyip tekrar çağırabilirsin.",
      read_only=True)
async def project_run(ex: ToolExecution) -> str:
    svc, rt = _runtime(ex)
    if not any(t["status"] == "pending" for t in rt.tasks.values()):
        return "Çalıştırılacak bekleyen görev yok. Önce project_plan ile görev ekle ya da project_finish ile bitir."
    return await svc.run_pending(rt)


@tool(description="Projeyi bitirir: nihai özet raporunu kaydeder. Bütün görevler bittikten ve sonuçlar değerlendirildikten sonra çağır.",
      read_only=True)
async def project_finish(ex: ToolExecution, args: FinishArgs) -> ToolResult:
    svc, rt = _runtime(ex)
    if any(t["status"] in ("pending", "running") for t in rt.tasks.values()):
        return ToolResult("Bekleyen ya da çalışan görev var; önce project_run ile bitir.", is_error=True)
    bad = any(t["status"] in ("failed", "skipped", "cancelled") for t in rt.tasks.values())
    status = args.status if not (args.status == "done" and bad) else "partial"
    if rt.finished and not (rt.main and rt.main.done()):
        return ToolResult("Proje zaten bitti ve kaydedildi.")      # ilk çalıştırmada yinelenen çağrı
    ex.agent.project_finish_called = True       # tur sonunda durum yeniden hesaplanmasın
    if rt.finished:      # proje bittikten sonra sohbetten gelen turda: durumu ve özeti güncelle
        await svc._write_status(rt.project["owner_id"], rt.project["id"], status, args.summary, None, followup=True)
    else:
        await svc._finish(rt, status, args.summary, None)
    return ToolResult("Proje kaydedildi.")


async def apply(ctx, config: Config) -> None:
    await ctx.db.executescript(SCHEMA)
    # sunucu kapanırken yarım kalan projeler: başarısız say
    now = time.time()
    await ctx.db.execute("UPDATE project_tasks SET status='cancelled', finished_at=? WHERE status IN ('pending','running')", (now,))
    await ctx.db.execute("UPDATE projects SET status='failed', error='sunucu yeniden başlatıldı', finished_at=?, updated_at=?"
                         " WHERE status='running'", (now, now))
    svc = Projects(ctx, config)
    await ctx.provide("projects", svc)
    for t in (project_plan, project_run, project_finish):
        add_tool(ctx, t)

    def visible(agent, t) -> bool:
        if t.name in PROJECT_TOOLS:
            return agent is not None and getattr(agent, "project_id", None) is not None and agent.parent is None
        return True

    ctx.tools.add_filter(visible)

    def section(agent) -> str | None:
        pid = getattr(agent, "project_id", None)
        rt = svc.runs.get(pid or "")
        if rt is None or rt.orch is not agent:
            return None
        profiles = svc.allowed_agents(rt)
        roster = "\n".join(f"- {p['name']}: {p['description']}" for p in profiles) or "- (tanımlı alt ajan yok)"
        return (
            f"# Proje orkestratörü\nSen '{rt.project['name']}' projesinin orkestratörüsün. İşi kendin yapmazsın: görevlere bölersin, "
            "uygun alt ajanlara dağıtır, sonuçları birleştirirsin.\n"
            "Akış: (1) gerekirse dosyaları okuyup durumu anla; (2) `project_plan` ile görevleri tanımla; (3) `project_run` ile "
            "çalıştır ve sonuçları bekle; (4) sonuçları değerlendir, eksik varsa yeni görev ekleyip tekrar `project_run`; "
            "(5) `project_finish` ile nihai özeti yaz.\n"
            "Kurallar: görev açıklaması kendi içinde eksiksiz olmalı (alt ajan senin konuşmanı görmez). Birbirinden bağımsız "
            f"görevlere `depends_on` verme; böylece paralel çalışırlar (en fazla {rt.project['max_parallel']} eşzamanlı). Bir görevin "
            "çıktısına ihtiyaç duyan görevi `depends_on` ile bağla. Görev sayısını gerçekten gerekli olanla sınırla.\n"
            "Kullanılabilir ajanlar (`agent` alanına adını yaz; boş bırakırsan genel amaçlı ajan çalışır):\n" + roster
        )

    ctx.effect(ctx.system_prompt.section("projects", section, order=5))
    ctx.on("session/event", svc.on_session_event)
    ctx.on("agent/turn-end", svc.on_turn_end)

    def teardown() -> None:
        for rt in svc.runs.values():
            if rt.main and not rt.main.done():
                rt.main.cancel()
        for h in svc._notify_handles.values():
            h.cancel()

    ctx.effect(teardown)

    # ------------------------------------------------------------------ RPC
    gw = ctx.gateway

    async def p_list(user) -> list[dict[str, Any]]:
        return await svc.list(user["id"])

    async def p_get(user, project_id: str) -> dict[str, Any]:
        return await svc.get(user["id"], project_id)

    async def p_task(user, project_id: str, key: str) -> dict[str, Any]:
        return await svc.task_full(user["id"], project_id, key)

    async def p_create(user, name: str, prompt: str, model: str = "", mode: str = "auto", max_parallel: int = 3,
                       agents: list[str] | None = None, start: bool = True) -> dict[str, Any]:
        if start:            # başlatılamayacak proje taslak olarak kalmasın
            svc.check_runnable(user["id"], mode, model or None, agents)
        p = await svc.create(user["id"], name_=name, prompt=prompt, model=model or None, mode=mode,
                             max_parallel=max_parallel, agents=agents)
        if start:
            p = await svc.start(user["id"], p["id"])
        return p

    async def p_start(user, project_id: str) -> dict[str, Any]:
        return await svc.start(user["id"], project_id)

    async def p_cancel(user, project_id: str) -> bool:
        await svc.cancel(user["id"], project_id)
        return True

    async def p_delete(user, project_id: str) -> bool:
        await svc.delete(user["id"], project_id)
        return True

    async def p_message(user, project_id: str, text: str) -> bool:
        await svc.message(user["id"], project_id, text)
        return True

    ctx.effect(gw.expose("projects", {"list": p_list, "get": p_get, "task": p_task, "create": p_create, "start": p_start,
                                      "cancel": p_cancel, "delete": p_delete, "message": p_message}))
