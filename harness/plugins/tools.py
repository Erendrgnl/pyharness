"""Araç kaydı ve yürütme pipeline'ı (ctx.tools).

Pipeline (üçü de waterfall):
    tools/pre-execute  : izin / politika. {"kind": "allow"} ya da {"kind": "deny", "reason": ...}
    tools/execute      : yürütmeyi sarar (zaman aşımı, metrik)
    tools/post-execute : sonucu dönüştürür
Gözlem için: tools/result (emit)

Araç tanımlama::

    class Args(BaseModel):
        name: str

    @tool(description="Selamlar", read_only=True)
    async def greet(ex: ToolExecution, args: Args) -> str:
        return f"Merhaba {args.name}"

    add_tool(ctx, greet)
"""
from __future__ import annotations

import inspect
import json
import logging
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field, ValidationError

name = "tools"
inject = ()
log = logging.getLogger("harness.tools")

MAX_RESULT_CHARS = 30_000
MAX_TOOLS = 128          # sağlayıcı sınırı (OpenAI: en çok 128 araç)
# Görünür araç sayısı bunu aşarsa ertelenebilir araçlar (MCP) şemasız bırakılır: model adlarını görür, gerekenleri
# tool_search / tool_load ile yükler. Böylece onlarca MCP aracı her istekte şema token'ı yemez ve 128 sınırına takılmaz.
DEFER_ABOVE = 40
META_TOOLS = ("tool_search", "tool_load")


@dataclass
class Tool:
    name: str
    description: str
    parameters: type[BaseModel]
    execute: Callable[["ToolExecution", BaseModel], Awaitable[Any]]
    read_only: bool = False
    owner: str = ""
    # read_only onay istemini belirler; mutates ise salt okunur modda aracın görünüp görünmeyeceğini.
    # Varsayılan: not read_only. Onayı kendi içinde alan ama kayıt değiştiren araçlar (propose_*/update_*) True verir.
    mutates: bool | None = None
    # Ajanın araç izin listesini (allowed_tools: profildeki `tools`) aşabilir mi? Dinamik adlı araçlar (MCP) ve bir
    # yetkiye bağlı araçlar (skill_read) için kullanılır: izin listesi yalnızca yerleşik araç adlarını sayar; bu araçların
    # asıl görünürlüğünü yine kayıtlı filtreler (add_filter) belirler. None = aşamaz.
    allow_bypass: Callable[[Any], bool] | None = None
    # Ertelenebilir araç: çok araç varken şeması başta gönderilmez (bkz. DEFER_ABOVE). group/short_name listede gösterilir.
    deferrable: bool = False
    group: str = ""
    short_name: str = ""

    @property
    def changes_state(self) -> bool:
        return (not self.read_only) if self.mutates is None else self.mutates

    def schema(self) -> dict[str, Any]:
        params = self.parameters.model_json_schema()
        params.pop("title", None)
        return {"type": "function", "function": {"name": self.name, "description": self.description, "parameters": params}}


@dataclass
class ToolResult:
    content: str
    is_error: bool = False
    data: Any = None
    meta: dict[str, Any] = field(default_factory=dict)  # süre, onay kararı vb. (İzleme için)


@dataclass
class ToolExecution:
    agent: Any
    call_id: str
    name: str
    raw_arguments: str
    tool: Tool | None = None
    args: BaseModel | None = None
    meta: dict[str, Any] = field(default_factory=dict)

    @property
    def session(self):
        return self.agent.session

    @property
    def user_id(self) -> int:
        return self.agent.session.owner_id

    @property
    def workspace(self) -> Path:
        return self.agent.workspace


class _NoArgs(BaseModel):
    pass


def tool(name: str | None = None, *, description: str, read_only: bool = False, mutates: bool | None = None):
    def deco(fn: Callable[..., Awaitable[Any]]) -> Tool:
        params = list(inspect.signature(fn).parameters.values())
        model: type[BaseModel] = _NoArgs
        if len(params) >= 2:
            hints = fn.__annotations__
            ann = hints.get(params[1].name)
            if isinstance(ann, str):
                ann = fn.__globals__.get(ann)
            if inspect.isclass(ann) and issubclass(ann, BaseModel):
                model = ann

        async def run(ex: ToolExecution, args: BaseModel) -> Any:
            if len(params) >= 2:
                return await fn(ex, args)
            return await fn(ex)

        return Tool(name=name or fn.__name__, description=description, parameters=model, execute=run, read_only=read_only,
                    mutates=mutates)

    return deco


def add_tool(ctx, t: Tool) -> None:
    t.owner = ctx.plugin.id if ctx.plugin else "root"
    ctx.effect(ctx.tools.register(t))


def _to_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value, ensure_ascii=False, indent=2, default=str)
    except TypeError:
        return str(value)


class ToolRegistry:
    def __init__(self, ctx) -> None:
        self.ctx = ctx
        self._tools: dict[str, Tool] = {}
        self._filters: list[Callable[[Any, Tool], bool]] = []

    def register(self, t: Tool) -> Callable[[], None]:
        if t.name in self._tools:
            raise ValueError(f"araç zaten kayıtlı: {t.name}")
        self._tools[t.name] = t

        def dispose() -> None:
            if self._tools.get(t.name) is t:
                del self._tools[t.name]

        return dispose

    def add_filter(self, fn: Callable[[Any, Tool], bool]) -> Callable[[], None]:
        """Görünürlük filtresi: ``fn(agent, tool)`` False dönerse araç o ajana görünmez ve çağrılamaz.

        ``agent`` None olabilir (ajansız listeleme); filtre bunu da ele almalı. Senkron olmalı.
        """
        self._filters.append(fn)

        def dispose() -> None:
            if fn in self._filters:
                self._filters.remove(fn)

        return dispose

    def get(self, name_: str) -> Tool | None:
        return self._tools.get(name_)

    def list(self, agent: Any = None) -> list[Tool]:
        tools = self._visible(agent)
        if not self.deferred(agent):      # arama/yükleme araçları yalnızca ertelenmiş araç varken görünür
            tools = [t for t in tools if t.name not in META_TOOLS]
        return tools

    def deferred(self, agent: Any = None) -> list[Tool]:
        """Şeması henüz modele gönderilmeyen (ertelenmiş) araçlar; ajan tool_load ile yükleyince listeden çıkar."""
        tools = self._visible(agent)
        if sum(1 for t in tools if t.name not in META_TOOLS) <= DEFER_ABOVE:
            return []
        loaded = getattr(agent, "loaded_tools", None) or set()
        return [t for t in tools if t.deferrable and t.name not in loaded]

    def _visible(self, agent: Any = None) -> list[Tool]:
        tools = list(self._tools.values())
        allowed = getattr(agent, "allowed_tools", None) if agent is not None else None
        denied = getattr(agent, "denied_tools", None) if agent is not None else None
        if allowed is not None:
            tools = [t for t in tools if t.name in allowed or (t.allow_bypass is not None and t.allow_bypass(agent))]
        if denied:
            tools = [t for t in tools if t.name not in denied]
        for f in self._filters:
            tools = [t for t in tools if f(agent, t)]
        return sorted(tools, key=lambda t: t.name)

    def schemas(self, agent: Any = None) -> list[dict[str, Any]]:
        """Modele giden araç şemaları. Sağlayıcılar araç sayısını sınırlar (OpenAI: 128): aşılırsa yerleşik araçlar
        korunur, MCP araçları ada göre sıralı kesilir (sunucu tanımında ``tools_allow`` ile daraltılabilir)."""
        hidden = {t.name for t in self.deferred(agent)}
        tools = [t for t in self.list(agent) if t.name not in hidden]
        if len(tools) > MAX_TOOLS:
            builtin = [t for t in tools if getattr(t, "mcp_server", None) is None]
            external = [t for t in tools if getattr(t, "mcp_server", None) is not None]
            tools = sorted(builtin + external[:max(0, MAX_TOOLS - len(builtin))], key=lambda t: t.name)
            if (agent is None or not getattr(agent, "_tools_trim_warned", False)):
                log.warning("araç sayısı sınırı (%d) aşıldı: %d MCP aracı modele gönderilmiyor; sunucu tanımında "
                            "tools_allow kullan", MAX_TOOLS, len(external) - (len(tools) - len(builtin)))
                if agent is not None:
                    agent._tools_trim_warned = True
        return [t.schema() for t in tools]

    async def execute(self, agent: Any, call: dict[str, Any]) -> ToolResult:
        started = time.time()
        result = await self._execute(agent, call)
        result.meta.setdefault("start", started)
        result.meta["end"] = time.time()
        return result

    async def _execute(self, agent: Any, call: dict[str, Any]) -> ToolResult:
        ex = ToolExecution(agent=agent, call_id=call["id"], name=call["name"], raw_arguments=call.get("arguments") or "")
        visible = {t.name for t in self.list(agent)}
        ex.tool = self._tools.get(call["name"]) if call["name"] in visible else None
        if ex.tool is None:
            return ToolResult(f"Bilinmeyen araç: {call['name']}", is_error=True)
        if any(t.name == ex.tool.name for t in self.deferred(agent)):
            return ToolResult(f"'{call['name']}' aracının şeması henüz yüklenmedi: önce tool_load ile yükle "
                              "(adı bilmiyorsan tool_search).", is_error=True)
        try:
            raw = json.loads(ex.raw_arguments) if ex.raw_arguments.strip() else {}
            ex.args = ex.tool.parameters.model_validate(raw)
        except (json.JSONDecodeError, ValidationError) as exc:
            return ToolResult(f"Geçersiz argümanlar: {exc}", is_error=True)

        decision = await self.ctx.waterfall("tools/pre-execute", ex, final=lambda _ex: {"kind": "allow"})
        if not decision or decision.get("kind") != "allow":
            reason = (decision or {}).get("reason", "politika tarafından reddedildi")
            result = ToolResult(f"Araç çağrısı reddedildi: {reason}", is_error=True, meta=_public_meta(ex))
            await self.ctx.emit("tools/result", ex, result)
            return result

        run_started = time.time()

        async def run(e: ToolExecution) -> ToolResult:
            try:
                value = await e.tool.execute(e, e.args)
            except Exception as exc:  # araç hatası modele geri döner
                log.info("araç hatası %s: %r", e.name, exc)
                return ToolResult(f"{type(exc).__name__}: {exc}", is_error=True)
            if isinstance(value, ToolResult):
                return value
            return ToolResult(_to_text(value), data=value)

        result = await self.ctx.waterfall("tools/execute", ex, final=run)
        result = await self.ctx.waterfall("tools/post-execute", ex, result, final=lambda _e, r: r)
        if len(result.content) > MAX_RESULT_CHARS:
            cut = len(result.content) - MAX_RESULT_CHARS
            result.content = result.content[:MAX_RESULT_CHARS] + f"\n... [{cut} karakter kesildi]"
        result.meta.update(_public_meta(ex))
        result.meta["run_start"] = run_started
        await self.ctx.emit("tools/result", ex, result)
        return result


def _public_meta(ex: ToolExecution) -> dict[str, Any]:
    """ex.meta içinden günlüğe yazılabilir (JSON) alanlar."""
    out: dict[str, Any] = {}
    for k, v in ex.meta.items():
        if k.startswith("_") or k == "access_once":
            continue
        if isinstance(v, (str, int, float, bool, list, dict)) or v is None:
            out[k] = v
    return out


class SearchArgs(BaseModel):
    query: str = Field("", description="Aranacak anahtar sözcükler (araç adı ya da işlev); boşsa ertelenmiş araçlar listelenir")
    limit: int = Field(15, ge=1, le=50)


class LoadArgs(BaseModel):
    names: list[str] = Field(description="Yüklenecek araçlar: tam ad, ya da ertelenmiş listedeki kısa ad "
                                         "(belirsizse 'sunucu__ad'). En çok 20.", max_length=20)


def _words(text: str) -> set[str]:
    return {w for w in re.split(r"[^a-z0-9]+", text.lower()) if w}


@tool(description="Şeması henüz yüklenmemiş (ertelenmiş) araçlar arasında ada ve açıklamaya göre arar. "
                  "Bulduğun araçları tool_load ile yükle.", read_only=True)
async def tool_search(ex: ToolExecution, args: SearchArgs) -> str:
    pool = ex.agent.ctx.tools.deferred(ex.agent)
    q = _words(args.query)
    scored = []
    for t in pool:
        name_w, desc_w = _words(t.short_name or t.name), _words(t.description)
        score = 3 * len(q & name_w) + len(q & desc_w) + sum(2 for w in q if len(w) > 2 and w in (t.short_name or t.name).lower())
        if not q or score:
            scored.append((-score, t.name, t))
    scored.sort(key=lambda x: (x[0], x[1]))
    if not scored:
        return "Eşleşen ertelenmiş araç yok."
    lines = [f"- {t.group + '__' if t.group else ''}{t.short_name or t.name}: {t.description.split(chr(10))[0][:160]}"
             for _, _, t in scored[:args.limit]]
    more = f"\n(+{len(scored) - args.limit} eşleşme daha; sorguyu daralt)" if len(scored) > args.limit else ""
    return "\n".join(lines) + more


@tool(description="Ertelenmiş araçların şemasını yükler; yüklenen araçlar bir sonraki adımdan itibaren normal araç gibi "
                  "çağrılabilir.", read_only=True)
async def tool_load(ex: ToolExecution, args: LoadArgs) -> str:
    reg: ToolRegistry = ex.agent.ctx.tools
    pool = reg.deferred(ex.agent)
    room = MAX_TOOLS - (len(reg.list(ex.agent)) - len(pool))
    loaded: set[str] = ex.agent.__dict__.setdefault("loaded_tools", set())
    done, problems = [], []
    for want in args.names:
        hits = [t for t in pool if t.name == want or t.name.endswith("__" + want)]
        if len(hits) != 1:
            problems.append(f"{want}: " + ("bulunamadı (tool_search dene)" if not hits else "belirsiz, 'sunucu__ad' biçimini kullan"))
        elif hits[0].name in loaded:
            continue
        elif room <= 0:
            problems.append(f"{want}: araç sınırı ({MAX_TOOLS}) doldu")
        else:
            loaded.add(hits[0].name)
            done.append(hits[0].short_name or hits[0].name)
            room -= 1
    out = (f"Yüklendi: {', '.join(done)}. Bir sonraki adımda çağırabilirsin." if done else "Yeni araç yüklenmedi.")
    return out + ("\nSorunlar:\n" + "\n".join(problems) if problems else "")


async def apply(ctx, config) -> None:
    await ctx.provide("tools", ToolRegistry(ctx))
    for t in (tool_search, tool_load):
        t.allow_bypass = lambda agent: True        # profil araç listesi bunları saklamasın
        add_tool(ctx, t)
