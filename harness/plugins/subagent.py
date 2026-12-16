"""Alt ajanlar (ctx.subagents): geçici ve tanımlı (kayıtlı) alt ajanlar.

Tanımlı alt ajan: adı, ne zaman kullanılacağını anlatan açıklaması, talimatları
(sistem prompt'u), izin verilen araçları ve isteğe bağlı modeliyle kaydedilmiş
bir profil. Ana ajan bunları sistem prompt'unda görür ve ``spawn_agents``
aracında ``agent`` alanıyla adıyla çağırır. Profiller arayüzdeki "Alt ajanlar"
sayfasından ya da ajanın ``save_subagent`` aracıyla (onayla) kaydedilir.

Her alt ajan kendi oturum günlüğüne sahiptir (``parent_id`` ile ebeveyne bağlı),
ebeveynin izin modunu ve klasör izinlerini paylaşır, ebeveyn iptal edilince iptal
edilir. Birden fazla görev paralel çalışır.
"""
from __future__ import annotations

import asyncio
import json
import re
import time
from typing import Any

from pydantic import BaseModel, Field

from harness.diffutil import changes
from harness.plugins.tools import ToolExecution, add_tool, tool

name = "subagent"
inject = ("agents", "tools", "db", "system_prompt", "llm", "approval")

SCHEMA = """
CREATE TABLE IF NOT EXISTS subagent_defs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    owner_id INTEGER NOT NULL,
    name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    instructions TEXT NOT NULL DEFAULT '',
    tools TEXT,
    model TEXT,
    paths TEXT,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    UNIQUE(owner_id, name)
);
"""

CHOICES = [{"id": "allow", "label": "İzin ver", "primary": True}, {"id": "deny", "label": "Reddet", "danger": True}]
NAME_RX = re.compile(r"^[a-z0-9][a-z0-9_-]{1,40}$")

CHILD_PROMPT = (
    "Sen bir alt ajansın. Ebeveyn ajan sana aşağıdaki görevi verdi. Görevi bağımsız olarak "
    "tamamla ve sonunda bulgularını özetleyen tek bir nihai yanıt yaz; bu yanıt ebeveyne iletilecek.\n\n"
    "Görev:\n"
)

RESUME_PROMPT = (
    "Ebeveyn ajan sana yeni bir mesaj gönderdi: bu, önceki görevinin devamı ya da ek bir soru. Önceki "
    "konuşmanı ve bulgularını kullan; işi bitirince bulgularını özetleyen tek bir nihai yanıt yaz.\n\n"
    "Mesaj:\n"
)


def _row(r: dict[str, Any]) -> dict[str, Any]:
    r = dict(r)
    r["tools"] = json.loads(r["tools"]) if r.get("tools") else None
    r["paths"] = json.loads(r["paths"]) if r.get("paths") else []     # [{"path": ..., "write": bool}]
    return r


class Subagents:
    def __init__(self, ctx) -> None:
        self.ctx = ctx
        self.db = ctx.db
        self._defs: dict[int, dict[str, dict[str, Any]]] = {}  # owner_id → ad → profil
        self._resuming: set[str] = set()  # şu an devam ettirilen alt ajan oturumları

    async def load_all(self) -> None:
        self._defs.clear()
        for r in await self.db.fetchall("SELECT * FROM subagent_defs ORDER BY name"):
            self._defs.setdefault(r["owner_id"], {})[r["name"]] = _row(r)

    # ------------------------------------------------------------- profiller
    def list(self, owner_id: int) -> list[dict[str, Any]]:
        return list(self._defs.get(owner_id, {}).values())

    def get(self, owner_id: int, name_: str) -> dict[str, Any] | None:
        return self._defs.get(owner_id, {}).get(name_)

    def check(self, name: str, description: str, tools: list[str] | None, model: str | None) -> str:
        """Profil alanlarını doğrular; normalleştirilmiş adı döndürür."""
        name = name.strip().lower()
        if not NAME_RX.match(name):
            raise ValueError("ad küçük harf, rakam, - ve _ içermeli (2-41 karakter), örn. kod-inceleyici")
        if not description.strip():
            raise ValueError("açıklama boş olamaz; ana ajan bu alt ajanı ne zaman kullanacağını buradan anlar")
        if model:
            self.ctx.llm.resolve(model)
        if tools is not None:
            known = {t.name for t in self.ctx.tools.list()}
            unknown = [t for t in tools if t not in known]
            if unknown:
                raise ValueError(f"bilinmeyen araç: {', '.join(unknown)}")
        return name

    async def save(self, owner_id: int, *, name: str, description: str, instructions: str,
                   tools: list[str] | None = None, model: str | None = None,
                   original_name: str | None = None, paths: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        """``paths``: profilin kalıcı erişim yolları ``[{"path", "write"}]``; None = güncellemede mevcut olan korunur."""
        name = self.check(name, description, tools, model)
        now = time.time()
        tools_json = json.dumps(tools) if tools is not None else None
        prev = original_name or name
        existing = self.get(owner_id, prev)
        if paths is not None:
            access = self.ctx.get("access")
            if paths and access is None:
                raise ValueError("klasör erişimi eklentisi (access) kapalı; profile yol tanımlanamaz")
            paths = access.validate_paths(owner_id, paths) if paths else []
        else:
            paths = list(existing["paths"]) if existing else []
        paths_json = json.dumps(paths, ensure_ascii=False)
        if existing:
            if prev != name and self.get(owner_id, name):
                raise ValueError(f"'{name}' adında bir alt ajan zaten var")
            await self.db.execute(
                "UPDATE subagent_defs SET name=?, description=?, instructions=?, tools=?, model=?, paths=?, updated_at=?"
                " WHERE id=?",
                (name, description, instructions, tools_json, model or None, paths_json, now, existing["id"]))
        else:
            await self.db.execute(
                "INSERT INTO subagent_defs(owner_id,name,description,instructions,tools,model,paths,created_at,updated_at)"
                " VALUES(?,?,?,?,?,?,?,?,?)",
                (owner_id, name, description, instructions, tools_json, model or None, paths_json, now, now))
        await self.load_all()
        self.refresh_open(owner_id)
        await self.ctx.emit("subagents/changed", owner_id)
        return self.get(owner_id, name)

    async def delete(self, owner_id: int, name_: str) -> None:
        await self.db.execute("DELETE FROM subagent_defs WHERE owner_id=? AND name=?", (owner_id, name_))
        await self.load_all()
        self.refresh_open(owner_id)
        await self.ctx.emit("subagents/changed", owner_id)

    def apply_profile(self, agent) -> None:
        pname = agent.session.meta.get("profile")
        if not pname:
            return
        prof = self.get(agent.session.owner_id, pname)
        if prof is None:
            return
        agent.profile = prof
        if prof["tools"] is not None:
            agent.allowed_tools = self._profile_tools(agent, prof)

    @staticmethod
    def _tool_limit(agent) -> set[str] | None:
        if agent.parent is None or not agent.inherit_tool_limit:
            return None
        return agent.parent.allowed_tools

    def _profile_tools(self, agent, prof) -> set[str] | None:
        limit = self._tool_limit(agent)
        if prof["tools"] is None:
            return limit
        allowed = set(prof["tools"])
        return allowed & limit if limit is not None else allowed

    def refresh_open(self, owner_id: int) -> None:
        """Profil kaydedilince bellekteki açık oturumlar da güncel profili kullansın.

        Talimat (sistem prompt'u her adımda yeniden kurulur), araç listesi ve klasör izinleri hemen geçerli olur;
        model değişikliği yalnızca yeni oturumlara uygulanır. Ebeveynler çocuklardan önce işlenir ki çocuklar
        ebeveynin güncel araç listesiyle kesişsin. Silinen profilin açık oturumları son hâlini korur.
        """
        by_id = {p["id"]: p for p in self._defs.get(owner_id, {}).values()}
        agents = [a for a in self.ctx.agents.agents.values() if a.session.owner_id == owner_id]
        for agent in sorted(agents, key=lambda a: a.depth):
            if agent.profile is not None:
                prof = by_id.get(agent.profile.get("id"))
                if prof is None:
                    continue
                agent.profile = prof
                agent.allowed_tools = self._profile_tools(agent, prof)
            elif agent.parent is not None and agent.inherit_tool_limit:
                agent.allowed_tools = agent.parent.allowed_tools

    # ------------------------------------------------------------- çalıştırma
    def _inherit(self, child, parent) -> None:
        """İzinler ebeveynle paylaşılır; onay istekleri aynı kullanıcıya gider."""
        max_depth = self.ctx.settings.agent.max_subagent_depth
        child.interactive = parent.interactive
        child.session_allowed = parent.session_allowed
        if child.allowed_tools is None:
            child.allowed_tools = parent.allowed_tools
        child.denied_tools = set(parent.denied_tools)
        if child.depth >= max_depth:
            child.denied_tools.add("spawn_agents")

    async def _resume_target(self, parent, session_id: str):
        """Ebeveynin daha önce başlattığı alt ajanı bulur; başkasınınkine ya da çalışana izin vermez."""
        s = await self.ctx.sessions.get(session_id)
        if (s is None or s.owner_id != parent.session.owner_id or s.meta.get("parent_id") != parent.id
                or s.meta.get("origin") != "subagent"):
            raise ValueError(f"devam ettirilecek alt ajan bulunamadı: {session_id} (yalnızca bu oturumda başlattığın "
                             f"alt ajanların oturum id'si kullanılabilir)")
        child = await self.ctx.agents.open(session_id)
        if child is None or child.parent is not parent:
            raise ValueError(f"devam ettirilecek alt ajan bulunamadı: {session_id}")
        if child.status == "running" or not child._idle.is_set():
            raise ValueError(f"alt ajan {session_id} şu an çalışıyor; bitmesini bekle")
        return child

    async def spawn(self, parent, task: str, *, profile: str | None = None, session: str | None = None,
                    timeout: float | None = None) -> dict[str, Any]:
        max_depth = self.ctx.settings.agent.max_subagent_depth
        if session:
            if profile:
                raise ValueError("session (devam) ile agent (yeni profil) birlikte verilemez; profil ilk "
                                 "başlatmada belirlenir")
            if session in self._resuming:       # await'ten önce eklenir: eşzamanlı iki devamı engeller
                raise ValueError(f"alt ajan {session} şu an çalışıyor; bitmesini bekle")
            self._resuming.add(session)
            try:
                child = await self._resume_target(parent, session)
            except BaseException:
                self._resuming.discard(session)
                raise
            profile = (child.profile or {}).get("name")
            prompt = RESUME_PROMPT + task
            source_title = child.session.meta.get("title", "")
        else:
            if parent.depth >= max_depth:
                raise RuntimeError(f"alt ajan derinlik sınırı ({max_depth}) aşıldı")
            prof = None
            if profile:
                prof = self.get(parent.session.owner_id, profile)
                if prof is None:
                    names = ", ".join(self._defs.get(parent.session.owner_id, {})) or "yok"
                    raise ValueError(f"tanımlı alt ajan bulunamadı: {profile} (mevcut: {names})")
            title = (f"{profile}: " if profile else "") + task.strip().replace("\n", " ")[:60]
            child = await self.ctx.agents.create(parent.session.owner_id, origin="subagent", parent=parent,
                                                 title=title, profile=profile,
                                                 model=(prof or {}).get("model") or parent.model)
            prompt = CHILD_PROMPT + task
            source_title = child.session.meta["title"]
        try:
            self._inherit(child, parent)
            await self.ctx.emit("agent/stream", parent, {"type": "subagent", "session_id": child.id,
                                                         "title": source_title, "profile": profile})
            result = await child.run(prompt, source="parent", timeout=timeout)
        except asyncio.CancelledError:
            await child.cancel()
            raise
        finally:
            self._resuming.discard(child.id)
        result["profile"] = profile
        return result


# ------------------------------------------------------------------ araçlar
class TaskItem(BaseModel):
    task: str = Field(description="Alt ajana verilecek, kendi içinde eksiksiz görev tanımı")
    agent: str | None = Field(None, description="Tanımlı bir alt ajanın adı; boşsa genel amaçlı alt ajan")
    session: str | None = Field(None, description="Daha önce başlattığın alt ajanın oturum id'si (önceki sonuçta "
                                                  "'(oturum <id>)' olarak yazar). Verilirse yeni alt ajan açılmaz: görev "
                                                  "o alt ajana yeni mesaj olarak gider ve önceki bağlamını korur. "
                                                  "agent alanıyla birlikte verilmez.")


class SpawnArgs(BaseModel):
    tasks: list[TaskItem] = Field(min_length=1, max_length=5, description="Her biri ayrı bir alt ajanda paralel çalışır")


@tool(description="Bir ya da birden fazla alt ajan başlatır; görevler paralel çalışır ve her birinin nihai yanıtı "
                  "döner. Bağımsız alt işleri bölmek, ana bağlamı kirletmeden araştırma yapmak ya da tanımlı bir "
                  "uzman alt ajanı (agent alanıyla) çağırmak için kullan. Bitmiş bir alt ajana ek soru sormak ya da işine devam "
                  "ettirmek için görevde session alanına onun oturum id'sini ver; böylece sıfırdan başlamaz.")
async def spawn_agents(ex: ToolExecution, args: SpawnArgs) -> str:
    subagents = ex.agent.ctx.subagents
    results = await asyncio.gather(*(subagents.spawn(ex.agent, t.task, profile=t.agent, session=t.session) for t in args.tasks),
                                   return_exceptions=True)
    parts = []
    for i, (item, res) in enumerate(zip(args.tasks, results), 1):
        label = f"Alt ajan {i}" + (f" ({item.agent})" if item.agent else "") + (" [devam]" if item.session else "")
        if isinstance(res, BaseException):
            parts.append(f"## {label}\nGörev: {item.task[:200]}\nHATA: {res}")
        else:
            parts.append(f"## {label} [{res['status']}] (oturum {res['session_id']})\n"
                         f"{res['output'] or res.get('error') or '(yanıt yok)'}")
    return "\n\n".join(parts)


class SaveArgs(BaseModel):
    name: str = Field(description="Kısa ad: küçük harf, rakam, - ve _ (örn. kod-inceleyici)")
    description: str | None = Field(None, description="Ana ajanın bu alt ajanı ne zaman kullanacağını anlatan bir-iki cümle "
                                                      "(yeni profilde zorunlu; güncellemede boşsa değişmez)")
    instructions: str | None = Field(None, description="Alt ajanın sistem talimatı: rolü, nasıl çalışacağı, çıktı biçimi "
                                                       "(yeni profilde zorunlu; güncellemede boşsa değişmez)")
    tools: list[str] | None = Field(None, description="İzin verilen araç adları; belirtilmezse güncellemede değişmez, yeni "
                                                      "profilde ebeveynin bütün araçları. null = bütün araçlar")
    reason: str = Field("", description="Kullanıcıya gösterilecek kısa gerekçe")


@tool(description="Alt ajan profili oluşturur ya da var olanı günceller. Her zaman kullanıcı onayı ister; onay kartında "
                  "eski ve yeni değerler gösterilir. Güncellemede yalnızca verdiğin alanlar değişir. "
                  "Sonra spawn_agents içinde agent alanıyla çağrılabilir.", read_only=True, mutates=True)
async def save_subagent(ex: ToolExecution, args: SaveArgs) -> str:
    agent = ex.agent
    svc: Subagents = agent.ctx.subagents
    if agent.parent is not None or not agent.interactive:
        raise PermissionError("bu oturum alt ajan profili oluşturamaz/değiştiremez; yalnızca kullanıcıyla etkileşimli "
                              "ana oturumlar onay isteyebilir")
    uid = agent.session.owner_id
    name_ = args.name.strip().lower()
    old = svc.get(uid, name_)
    if old is None and (not args.description or not args.instructions):
        raise ValueError("yeni profil için description ve instructions gerekli")
    new = {
        "description": args.description if args.description is not None else (old or {}).get("description", ""),
        "instructions": args.instructions if args.instructions is not None else (old or {}).get("instructions", ""),
        "tools": args.tools if "tools" in args.model_fields_set else (old or {}).get("tools"),
    }
    svc.check(name_, new["description"], new["tools"], (old or {}).get("model"))
    labels = {"description": "açıklama", "instructions": "talimat", "tools": "izinli araçlar (boş = hepsi)"}
    if old is None:
        detail = {"alt ajan": name_, "açıklama": new["description"], "talimat": new["instructions"],
                  "izinli araçlar": ", ".join(new["tools"]) if new["tools"] is not None else "ebeveynin bütün araçları"}
        title = f"Alt ajan profili oluştur: {name_}"
    else:
        diff = changes({k: old.get(k) for k in new}, new, labels)
        if not diff:
            return f"'{name_}' profilinde değişiklik yok."
        detail = {"alt ajan": name_, **diff}
        title = f"Alt ajan profilini güncelle: {name_}"
    detail["gerekçe"] = args.reason or "-"
    decision = await agent.ctx.approval.ask(agent, kind="subagent", call_id=ex.call_id, title=title, detail=detail,
                                            choices=CHOICES)
    if decision != "allow":
        return f"Kullanıcı '{name_}' alt ajan profilini {'oluşturmayı' if old is None else 'güncellemeyi'} kabul etmedi."
    prof = await svc.save(uid, name=name_, description=new["description"], instructions=new["instructions"],
                          tools=new["tools"], model=(old or {}).get("model"))
    return f"Alt ajan '{prof['name']}' {'oluşturuldu' if old is None else 'güncellendi'}."


async def apply(ctx, config) -> None:
    await ctx.db.executescript(SCHEMA)
    cols = {r["name"] for r in await ctx.db.fetchall("PRAGMA table_info(subagent_defs)")}
    if "paths" not in cols:                                   # eski veritabanı: sütunu ekle
        await ctx.db.execute("ALTER TABLE subagent_defs ADD COLUMN paths TEXT")
    svc = Subagents(ctx)
    await svc.load_all()
    await ctx.provide("subagents", svc)
    add_tool(ctx, spawn_agents)
    add_tool(ctx, save_subagent)

    async def on_created(agent):
        svc.apply_profile(agent)

    ctx.on("agent/created", on_created)
    for agent in ctx.agents.agents.values():
        svc.apply_profile(agent)

    def section(agent) -> str | None:
        defs = svc.list(agent.session.owner_id)
        if not defs or "spawn_agents" in agent.denied_tools:
            return None
        lines = [f"- {d['name']}: {d['description']}" for d in defs if d["name"] != (agent.profile or {}).get("name")]
        if not lines:
            return None
        return ("# Tanımlı alt ajanlar\nUygun olduğunda spawn_agents aracında agent alanıyla çağır:\n" + "\n".join(lines))

    ctx.effect(ctx.system_prompt.section("subagents", section, order=20))
