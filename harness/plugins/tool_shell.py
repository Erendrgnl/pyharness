"""Modelin kabuk aracı: bash.

Komut varsayılan olarak çalışma dizininde çalışır. ``cwd`` ile izin verilmiş
başka bir klasörde çalıştırılabilir (yazma izni gerekir). Sandbox açıksa (sandbox.mode: auto/bwrap/seatbelt)
komut yalnızca ajanın izinli köklerini (çalışma dizini, oturuma/profile/zamanlanmış göreve verilen klasörler) ve altlarını
görür; sandbox yoksa gözetimsiz (zamanlanmış/API) ajanlar bash kullanamaz.
"""
from __future__ import annotations

import os

from pydantic import BaseModel, Field

from harness.pathguard import GuardError, Guard

from harness.plugins.tools import ToolExecution, add_tool, tool

name = "tool_shell"
inject = ("tools", "shell", "access")


class BashArgs(BaseModel):
    command: str = Field(description="Çalıştırılacak bash komutu")
    cwd: str | None = Field(None, description="Çalışma klasörü; boşsa çalışma dizini. Dışarıdaysa izin istenir")
    timeout: int = Field(120, ge=1, le=1800, description="Saniye cinsinden zaman aşımı")


@tool(description="Bir bash komutu çalıştırır ve birleşik çıktıyı döndürür. Etkileşimli komutlar desteklenmez. Komut yalnızca "
                  "erişebildiğin klasörlere (çalışma dizini + sana verilen klasörler, altları dahil) dokunabilir; başka bir "
                  "yola dokunan komut çalıştırılmaz. eval, sh -c, sudo, $HOME gibi yapıları kullanma.")
async def bash(ex: ToolExecution, args: BashArgs) -> str:
    ctx = ex.agent.ctx
    cwd = ex.workspace
    sandbox = ctx.shell.sandbox
    cfg = ctx.settings.sandbox
    guard_on = not sandbox.confined and cfg.path_guard
    if not sandbox.confined and not cfg.path_guard and not ex.agent.interactive and not cfg.allow_unconfined_unattended:
        # Gözetimsiz ajan (zamanlanmış görev, API, onların alt ajanları) kısıtsız bash ile her yola erişebilirdi.
        raise PermissionError(
            "bash bu oturumda kullanılamaz: komut yol sınırı olmadan (kısıtsız) çalışırdı ve gözetimsiz oturumlar "
            "yalnızca tanımlı klasörlere erişebilir. Yönetici config.yaml'da sandbox.mode'u auto/bwrap/seatbelt yapmalı "
            "ya da sandbox.path_guard: true ile yol denetimini açmalı; dosya araçları (read_file, write_file, grep...) "
            "kullanılabilir.")
    if args.cwd:
        # Sandbox açıkken klasörde çalışmak için okuma izni yeter: yazmayı işletim sistemi sınırı (salt okunur bağlama) engeller.
        # Sandbox yoksa komut her yere yazabileceğinden eskisi gibi yazma izni istenir.
        cwd = await ctx.access.resolve(ex, args.cwd, write=not sandbox.confined)
        if not cwd.is_dir():
            raise ValueError(f"klasör değil: {cwd}")
    if guard_on:
        # Yedek koruma: komut metnindeki her yol ajanın izinli köklerinden birinde olmalı (bkz. harness/pathguard.py)
        access, agent = ctx.access, ex.agent
        guard = Guard(lambda p, w: access.allowed(agent, p, w), cfg.extra_read_paths, os.path.expanduser("~"))
        try:
            guard.check(args.command, str(cwd))
        except GuardError as exc:
            ex.meta["path_guard"] = str(exc)
            raise PermissionError(
                f"Komut çalıştırılmadı (yol denetimi): {exc}. Yalnızca şu yerlere dokunabilirsin: "
                f"{access.describe_roots(agent)}. Başka bir yere ihtiyaç varsa kullanıcıdan/yöneticiden görevin ya da "
                "profilin klasör listesine eklenmesini iste; oturumda onay verebilen kullanıcıdan request_access ile "
                "izin alınabilir.") from None
    roots = ctx.access.roots(ex.agent)
    binds = [(str(p), w) for p, w in roots]
    res = await ctx.shell.run(args.command, cwd, timeout=args.timeout, binds=binds)
    head = f"[çıkış kodu: {res['exit_code']}]" + (" [ZAMAN AŞIMI]" if res["timed_out"] else "")
    out = f"{head}\n{res['output']}".rstrip()
    if sandbox.confined and res["exit_code"] != 0:
        out += sandbox_hint(res["output"], ctx.access.describe_roots(ex.agent), ctx.settings.sandbox.allow_network)
    return out


def sandbox_hint(output: str, roots: str, allow_network: bool) -> str:
    """Komut sandbox'ın engeline takılmış görünüyorsa, modele (ve kullanıcıya) nedenini açıklayan not."""
    low = output.lower()
    notes = []
    if "operation not permitted" in low:
        notes.append("izinli klasörlerin dışındaki bir yola erişmeye ya da salt okunur bir klasöre yazmaya çalışmış olabilir "
                     f"(erişebildiğin yerler: {roots}); izin kullanıcıdan/yöneticiden istenmeli, yolu kendin genişletemezsin")
    if not allow_network and any(k in low for k in ("could not resolve", "nodename nor servname", "name or service not known",
                                                    "network is unreachable", "failed to establish a new connection")):
        notes.append("bash'te ağ kapalı (sandbox.allow_network: false); paket indirme/uzak erişim yapılamaz")
    return ("\n[sandbox] Bu komut " + "; ".join(notes) + ".") if notes else ""


async def apply(ctx, config) -> None:
    add_tool(ctx, bash)
