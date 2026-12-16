"""İzin modları ve kullanıcı onayı (ctx.approval).

Modlar (oturum bazında):
    auto      : her araç çalışır
    ask       : salt okunur olmayan araçlar için kullanıcıya sorulur
    read-only : salt okunur olmayan araçlar reddedilir

Onay istekleri genel bir yapıdadır; başka eklentiler de (örn. klasör erişimi)
``ctx.approval.ask(...)`` ile kullanıcıya soru sorabilir. Etkileşimsiz oturumlar
(API, zamanlanmış görev) soramayacağı için reddeder. Verilen karar
``ex.meta["approval"]`` içine yazılır ve İzleme sekmesinde görünür.
Bu eklenti korunur; arayüzden ya da ajan tarafından kapatılamaz.
"""
from __future__ import annotations

import asyncio
import time
import uuid
from typing import Any

name = "approval"
inject = ("tools",)

TOOL_CHOICES = [
    {"id": "allow", "label": "İzin ver", "primary": True},
    {"id": "allow_session", "label": "Bu oturumda hep"},
    {"id": "deny", "label": "Reddet", "danger": True},
]


class ApprovalService:
    def __init__(self, ctx) -> None:
        self.ctx = ctx
        self.pending: dict[str, dict[str, Any]] = {}

    def list_for(self, owner_id: int) -> list[dict[str, Any]]:
        return [self._public(p) for p in self.pending.values() if p["owner_id"] == owner_id]

    @staticmethod
    def _public(p: dict[str, Any]) -> dict[str, Any]:
        return {k: v for k, v in p.items() if k != "future"}

    async def ask(self, agent, *, kind: str, title: str, detail: Any, choices: list[dict[str, Any]],
                  call_id: str | None = None) -> str:
        """Kullanıcıya sorar; seçilen ``choices[i]["id"]`` ya da ``timeout`` döner."""
        rid = uuid.uuid4().hex[:12]
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        root_id = agent.id
        a = agent
        while a.parent is not None:
            a = a.parent
            root_id = a.id
        entry = {
            "id": rid,
            "kind": kind,
            "owner_id": agent.session.owner_id,
            "session_id": agent.id,
            "root_session_id": root_id,
            "call_id": call_id,
            "title": title,
            "detail": detail,
            "choices": choices,
            "created_at": time.time(),
            "future": fut,
        }
        self.pending[rid] = entry
        await self.ctx.emit("approval/request", self._public(entry))
        try:
            return await asyncio.wait_for(fut, self.ctx.settings.agent.approval_timeout_s)
        except TimeoutError:
            return "timeout"
        finally:
            self.pending.pop(rid, None)
            await self.ctx.emit("approval/resolved", {"id": rid, "owner_id": entry["owner_id"], "session_id": agent.id})

    def answer(self, rid: str, owner_id: int, decision: str) -> bool:
        entry = self.pending.get(rid)
        if entry is None or entry["owner_id"] != owner_id:
            return False
        if decision not in {c["id"] for c in entry["choices"]}:
            raise ValueError("geçersiz karar")
        if not entry["future"].done():
            entry["future"].set_result(decision)
        return True


async def apply(ctx, config) -> None:
    service = ApprovalService(ctx)

    def mode_filter(agent, t) -> bool:
        """Salt okunur modda durumu değiştiren araçlar ajana hiç gösterilmez (çağrılamaz da)."""
        return agent is None or agent.mode != "read-only" or not t.changes_state

    ctx.effect(ctx.tools.add_filter(mode_filter))

    async def gate(ex, next_):
        tool = ex.tool
        mode = ex.agent.mode
        if tool.read_only:
            ex.meta["approval"] = "salt okunur araç"
            return await next_()
        if mode == "auto":
            ex.meta["approval"] = "tam yetki modu"
            return await next_()
        if tool.name in ex.agent.session_allowed:
            ex.meta["approval"] = "oturum boyunca izinli"
            return await next_()
        if mode == "read-only":
            ex.meta["approval"] = "reddedildi: salt okunur mod"
            return {"kind": "deny", "reason": "oturum salt okunur modda"}
        if not ex.agent.interactive:
            ex.meta["approval"] = "reddedildi: etkileşimsiz oturum"
            return {"kind": "deny", "reason": "onay gerekiyor ama oturum etkileşimsiz (API/zamanlanmış görev); "
                                               "bu işlem için oturumu 'auto' modda başlatın"}
        args = ex.args.model_dump() if ex.args is not None else {}
        started = time.time()
        decision = await service.ask(ex.agent, kind="tool", title=f"Araç: {tool.name}", detail=args,
                                     choices=TOOL_CHOICES, call_id=ex.call_id)
        waited = round(time.time() - started, 1)
        if decision == "allow_session":
            ex.agent.session_allowed.add(tool.name)
            ex.meta["approval"] = f"kullanıcı: bu oturumda hep ({waited} sn)"
            return await next_()
        if decision == "allow":
            ex.meta["approval"] = f"kullanıcı: izin verdi ({waited} sn)"
            return await next_()
        reason = "kullanıcı reddetti" if decision == "deny" else "onay zaman aşımına uğradı"
        ex.meta["approval"] = f"reddedildi: {reason}"
        return {"kind": "deny", "reason": reason}

    ctx.on("tools/pre-execute", gate, prepend=True)
    await ctx.provide("approval", service)
