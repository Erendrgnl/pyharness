"""Varsayılan ajan döngüsü (ctx.agents).

Bir tur:
    turn/start
      gelen kutusundaki mesajlar alınır → agent/pre-step (waterfall)
      user/message yazılır
      döngü: system prompt + günlükten türetilen geçmiş → LLM (canlı: agent/stream)
             assistant/message yazılır
             araç çağrısı varsa: ctx.tools.execute → tool/result yazılır → tekrar LLM
      agent/turn-stopping (serial; {"continue": "mesaj"} dönerse yeni tur)
    turn/end

Canlı event'ler: agent/stream, agent/status, agent/turn-end
"""
from __future__ import annotations

import asyncio
import logging
import time
import uuid
from pathlib import Path
from typing import Any

from harness.plugins.llm import LLMError

name = "agents"
inject = ("sessions", "llm", "tools", "system_prompt", "workspace")
log = logging.getLogger("harness.agents")

INTERACTIVE_ORIGINS = {"web"}


class Agent:
    def __init__(self, manager: "AgentManager", session, *, parent: "Agent | None" = None) -> None:
        self.manager = manager
        self.ctx = manager.ctx
        self.session = session
        self.parent = parent
        self.depth = 0 if parent is None else parent.depth + 1
        self.inbox: list[dict[str, Any]] = []
        self.status = "idle"
        self.allowed_tools: set[str] | None = None
        self.denied_tools: set[str] = set()
        self.session_allowed: set[str] = set()  # "bu oturumda hep izin ver"
        self.interactive = session.meta.get("origin") in INTERACTIVE_ORIGINS
        self.last_finish: str | None = None
        self.last_error: str | None = None
        self.grants: list[dict[str, Any]] = []  # oturuma özel ek erişim izinleri (access eklentisi)
        self.profile: dict[str, Any] | None = None  # tanımlı alt ajan profili (subagent eklentisi)
        # profil araçları ebeveynin araç listesiyle kesişsin mi (proje görevlerinde False: orkestratörün listesi geçmez)
        self.inherit_tool_limit = True
        self._current_request: tuple[dict[str, Any], float] | None = None
        self._task: asyncio.Task | None = None
        self._idle = asyncio.Event()
        self._idle.set()
        self._cancelling = False

    # ------------------------------------------------------------ özellikler
    @property
    def id(self) -> str:
        return self.session.id

    @property
    def mode(self) -> str:
        return self.session.meta.get("mode") or "ask"

    @property
    def model(self) -> str | None:
        return self.session.meta.get("model") or None

    @property
    def effort(self) -> str | None:
        return self.session.meta.get("effort") or None

    @property
    def workspace(self) -> Path:
        return self.ctx.workspace.for_user(self.session.owner_id)

    # ------------------------------------------------------------ girdi
    def followup(self, content: str, *, source: str = "user") -> str:
        mid = uuid.uuid4().hex[:12]
        self.inbox.append({"id": mid, "content": content, "source": source, "ts": time.time()})
        self._ensure_running()
        return mid

    def _ensure_running(self) -> None:
        if self._task is None or self._task.done():
            self._idle.clear()
            self._task = asyncio.create_task(self._run(), name=f"agent-{self.id}")

    async def wait_idle(self, timeout: float | None = None) -> bool:
        try:
            await asyncio.wait_for(self._idle.wait(), timeout)
            return True
        except TimeoutError:
            return False

    async def run(self, content: str, *, source: str = "user", timeout: float | None = None) -> dict[str, Any]:
        """Mesajı gönderir, tur bitene kadar bekler ve son yanıtı döndürür."""
        self.followup(content, source=source)
        await asyncio.sleep(0)
        finished = await self.wait_idle(timeout)
        return {
            "session_id": self.id,
            "status": self.last_finish if finished else "timeout",
            "output": self.session.final_text(),
            "error": self.last_error,
        }

    async def cancel(self) -> None:
        self.inbox.clear()
        if self._task and not self._task.done():
            self._cancelling = True
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        for child in self.manager.children_of(self):
            await child.cancel()

    # ------------------------------------------------------------ döngü
    async def _set_status(self, status: str) -> None:
        self.status = status
        await self.ctx.sessions.update(self.session, status=status)
        await self.ctx.emit("agent/status", self, status)

    async def _append(self, type_: str, data: dict[str, Any]) -> dict[str, Any]:
        return await self.ctx.sessions.append(self.session, type_, data)

    async def _run(self) -> None:
        await self._set_status("running")
        try:
            while self.inbox:
                await self._turn()
        finally:
            self._cancelling = False
            await self._set_status("idle")
            self._idle.set()

    async def _turn(self) -> None:
        claimed, self.inbox = self.inbox, []
        await self._append("turn/start", {})
        finish, steps = "stop", 0
        self.last_error = None
        try:
            decision = await self.ctx.waterfall(
                "agent/pre-step", self, claimed,
                final=lambda _a, msgs: {"kind": "enter", "messages": msgs},
            )
            if not decision or decision.get("kind") != "enter" or not decision.get("messages"):
                finish = "rejected"
                return
            for m in decision["messages"]:
                await self._append("user/message", {"id": m["id"], "content": m["content"], "source": m["source"]})
            if not self.session.meta.get("title"):
                first = decision["messages"][0]["content"].strip().replace("\n", " ")
                await self.ctx.sessions.update(self.session, title=first[:60])

            max_steps = self.ctx.settings.agent.max_steps
            while True:
                steps += 1
                if steps > max_steps:
                    finish = "max_steps"
                    break
                await self._sync_system_prompt()
                await self.ctx.emit("agent/pre-request", self)      # bağlam sıkıştırma gibi eklentiler burada çalışır
                messages = self.session.derive_messages()
                tools = self.ctx.tools.schemas(self)
                request_info = {
                    "step": steps,
                    "messages": len(messages),
                    "tools": [t["function"]["name"] for t in tools],
                    "upto_seq": len(self.session.events),
                }
                t_start = time.time()
                first_token: list[float] = []

                def on_chunk(c, _ft=first_token):
                    if not _ft and c.get("type") in ("text", "reasoning", "tool_call"):
                        _ft.append(time.time())
                    return self.ctx.emit("agent/stream", self, c)

                await self.ctx.emit("agent/stream", self, {"type": "step_start", "step": steps, "ts": t_start,
                                                           "request": request_info})
                self._current_request = (request_info, t_start)
                result = await self._complete(messages, tools, on_chunk, request_info)
                self._current_request = None
                t_end = time.time()
                await self._append("assistant/message", {
                    "content": result.content,
                    "reasoning": result.reasoning,
                    "tool_calls": result.tool_calls,
                    "finish_reason": result.finish_reason,
                    "usage": result.usage,
                    "model": result.model,
                    "request": {**request_info, "attempts": result.attempts},
                    "timing": {"start": t_start, "first_token": first_token[0] if first_token else None, "end": t_end},
                })
                if not result.tool_calls:
                    finish = "length" if result.finish_reason == "length" else "stop"
                    break
                for call in result.tool_calls:
                    await self.ctx.emit("agent/stream", self, {"type": "tool_start", "call": call, "ts": time.time()})
                    res = await self.ctx.tools.execute(self, call)
                    await self._append("tool/result", {
                        "call_id": call["id"], "name": call["name"],
                        "content": res.content, "is_error": res.is_error, "meta": res.meta,
                    })
                # araçlar çalışırken gelen mesajlar bir sonraki adıma girer (yönlendirme)
                if self.inbox:
                    queued, self.inbox = self.inbox, []
                    for m in queued:
                        await self._append("user/message", {"id": m["id"], "content": m["content"], "source": m["source"]})
        except asyncio.CancelledError:
            finish = "cancelled"
            if not self._cancelling:
                raise
            task = asyncio.current_task()
            if task is not None:
                task.uncancel()
            if self._current_request:
                info, t0 = self._current_request
                self._current_request = None
                await self._append("error", {"message": "Model isteği kullanıcı tarafından durduruldu.", "kind": "cancelled",
                                             "request": info, "timing": {"start": t0, "end": time.time()}})
            await self._repair_tool_results()
        except LLMError as exc:
            finish = "error"
            self.last_error = str(exc)
            data: dict[str, Any] = {"message": str(exc), "kind": "llm", "status": exc.status}
            if self._current_request:
                info, t0 = self._current_request
                data.update({"request": info, "timing": {"start": t0, "end": time.time()}})
                self._current_request = None
            await self._append("error", data)
        except Exception as exc:
            log.exception("tur hatası")
            finish = "error"
            self.last_error = f"{type(exc).__name__}: {exc}"
            await self._append("error", {"message": self.last_error})
        finally:
            self.last_finish = finish
            if finish != "cancelled" or self._cancelling:
                await asyncio.shield(self._append("turn/end", {"reason": finish, "steps": steps}))
            await self.ctx.emit("agent/turn-end", self, finish)
        if finish in ("stop", "length"):
            nxt = await self.ctx.serial("agent/turn-stopping", self)
            if isinstance(nxt, dict) and nxt.get("continue"):
                self.inbox.append({"id": uuid.uuid4().hex[:12], "content": nxt["continue"], "source": "hook", "ts": time.time()})

    async def _complete(self, messages, tools, on_chunk, request_info):
        """Modeli çağırır. Hata olursa ``agent/llm-error`` dinleyicileri (ör. bağlam sıkıştırma) bir kez
        ``{"retry": True}`` dönerek aynı adımı yeniden denetebilir; mesajlar günlükten yeniden türetilir."""
        try:
            return await self.ctx.llm.complete(self.model, messages, tools or None, on_chunk=on_chunk, effort=self.effort, agent=self)
        except LLMError as exc:
            fix = await self.ctx.serial("agent/llm-error", self, exc)
            if not (isinstance(fix, dict) and fix.get("retry")):
                raise
        messages = self.session.derive_messages()
        request_info.update({"messages": len(messages), "upto_seq": len(self.session.events)})
        return await self.ctx.llm.complete(self.model, messages, tools or None, on_chunk=on_chunk, effort=self.effort, agent=self)

    async def _sync_system_prompt(self) -> None:
        text = self.ctx.system_prompt.assemble(self)
        last = self.session.last("system/message")
        if last is None or last["data"].get("content") != text:
            await self._append("system/message", {"content": text})

    async def _repair_tool_results(self) -> None:
        """İptalde cevapsız kalan araç çağrılarına hata sonucu yazar; geçmiş tutarlı kalır."""
        last = self.session.last("assistant/message")
        if not last or not last["data"].get("tool_calls"):
            return
        answered = {e["data"]["call_id"] for e in self.session.events[last["seq"]:] if e["type"] == "tool/result"}
        for call in last["data"]["tool_calls"]:
            if call["id"] not in answered:
                await self._append("tool/result", {"call_id": call["id"], "name": call["name"],
                                                   "content": "Kullanıcı tarafından iptal edildi.", "is_error": True})


class AgentManager:
    def __init__(self, ctx) -> None:
        self.ctx = ctx
        self.agents: dict[str, Agent] = {}

    async def open(self, session_id: str) -> Agent | None:
        if session_id in self.agents:
            return self.agents[session_id]
        session = await self.ctx.sessions.get(session_id)
        if session is None:
            return None
        parent = None
        if session.meta.get("parent_id"):
            parent = await self.open(session.meta["parent_id"])
        agent = Agent(self, session, parent=parent)
        self.agents[session_id] = agent
        await self.ctx.serial("agent/created", agent)
        return agent

    async def create(self, owner_id: int, *, origin: str = "web", parent: Agent | None = None,
                     mode: str | None = None, model: str | None = None, title: str = "",
                     profile: str | None = None) -> Agent:
        session = await self.ctx.sessions.create(
            owner_id, origin=origin, parent_id=parent.id if parent else None,
            mode=mode or (parent.mode if parent else None),
            model=model or (parent.model if parent else None), title=title, profile=profile,
            effort=parent.effort if parent else None,
        )
        agent = await self.open(session.id)
        assert agent is not None
        return agent

    def get(self, session_id: str) -> Agent | None:
        return self.agents.get(session_id)

    def children_of(self, agent: Agent) -> list[Agent]:
        return [a for a in self.agents.values() if a.parent is agent]

    async def dispose(self) -> None:
        for agent in list(self.agents.values()):
            await agent.cancel()
        self.agents.clear()


async def apply(ctx, config) -> None:
    manager = AgentManager(ctx)

    async def on_deleted(sid: str) -> None:
        agent = manager.agents.pop(sid, None)
        if agent:
            await agent.cancel()

    ctx.on("session/deleted", on_deleted)
    ctx.effect(manager.dispose)
    await ctx.provide("agents", manager)
