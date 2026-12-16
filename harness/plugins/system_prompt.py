"""Sistem prompt'u bölümlerden birleştirir (ctx.system_prompt).

Eklentiler bölüm ekler::

    ctx.effect(ctx.system_prompt.section("my-plugin", lambda agent: "...", order=50))
"""
from __future__ import annotations

import datetime as dt
import platform
from collections.abc import Callable
from typing import Any

name = "system_prompt"
inject = ()

SectionFn = Callable[[Any], str | None]

MODES = {
    "auto": "auto: araçlar onaysız çalışır.",
    "ask": "ask: dosya yazan/komut çalıştıran araçlar için kullanıcıdan onay istenir; reddedilen işlemi aynen tekrar "
           "deneme, kullanıcıya ne yapmak istediğini sor.",
    "read-only": "read-only: yalnızca okuma araçları sana açıktır; değişiklik gerektiren bir iş istenirse bunu "
                 "kullanıcıya söyle.",
}


class SystemPrompt:
    def __init__(self) -> None:
        self._sections: dict[str, tuple[int, SectionFn]] = {}

    def section(self, key: str, fn: SectionFn, *, order: int = 100) -> Callable[[], None]:
        self._sections[key] = (order, fn)

        def dispose() -> None:
            if self._sections.get(key, (None, None))[1] is fn:
                del self._sections[key]

        return dispose

    def assemble(self, agent: Any) -> str:
        parts = []
        for _key, (_order, fn) in sorted(self._sections.items(), key=lambda kv: kv[1][0]):
            text = fn(agent)
            if text:
                parts.append(text.strip())
        return "\n\n".join(parts)


async def apply(ctx, config) -> None:
    sp = SystemPrompt()
    def persona(agent: Any) -> str:
        # tanımlı alt ajan profili varsa onun talimatı genel personanın yerine geçer
        prof = getattr(agent, "profile", None)
        if prof and prof.get("instructions"):
            return f"# Rolün: {prof['name']}\n{prof['instructions']}"
        return ctx.settings.agent.persona

    sp.section("persona", persona, order=0)

    def environment(agent: Any) -> str:
        return (
            "# Ortam\n"
            f"- Tarih: {dt.date.today().isoformat()}\n"
            f"- İşletim sistemi: {platform.system()}\n"
            f"- Çalışma dizini: {agent.workspace}\n"
            "- Dosya yolları çalışma dizinine göredir. Dizin dışına yalnızca kullanıcının verdiği klasör izinleriyle "
            "(request_access) çıkılabilir.\n"
            f"- İzin modu: {MODES.get(getattr(agent, 'mode', None), '-')}"
        )

    sp.section("environment", environment, order=10)
    await ctx.provide("system_prompt", sp)
