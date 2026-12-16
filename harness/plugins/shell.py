"""Komut çalıştırma (ctx.shell) ve sandbox (ctx.sandbox).

Sandbox modları (``sandbox.mode``):
    auto     : bwrap (Linux) ya da sandbox-exec/Seatbelt (macOS) varsa onunla sarılır, yoksa none
    bwrap    : bubblewrap; yalnızca sistem kütüphaneleri (salt okunur) ve ajanın izinli kökleri görünür
    seatbelt : sandbox-exec; okuma yalnızca sistem yolları ve izinli kökler, yazma yalnızca izinli yazma kökleri
    none     : komut doğrudan çalışır; dosya sistemi sınırı YOKTUR

Sınırlama açıkken bir komut yalnızca ajanın izinli köklerini (çalışma dizini, oturuma/profile/zamanlanmış göreve verilen
klasörler) ve altlarını görür; geri kalan her yol (harness veri dizini, başka kullanıcıların dizinleri, ev dizini...)
işletim sistemi düzeyinde reddedilir. Alt süreçte ``HOME`` ve ``TMPDIR`` çalışma dizinine alınır. Ağ ``allow_network``
ile açılır. Her modda alt sürecin ortamından API anahtarı içeren değişkenler silinir.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import shutil
import sys
from pathlib import Path
from typing import Any

from harness.compat import BASH_MISSING, find_bash, kill_tree, new_group_kwargs

name = "shell"
inject = ()
log = logging.getLogger("harness.shell")

MAX_OUTPUT = 200_000

# bwrap: kök dosya sistemi boş başlar; yalnızca bunlar (varsa) salt okunur bağlanır
BWRAP_SYSTEM = ["/usr", "/bin", "/sbin", "/lib", "/lib32", "/lib64", "/libx32", "/etc"]
# Seatbelt: içeriği okunabilen sistem yolları (dosya adı/meta verisi yine görünür; içerik ve dizin listesi değil)
SEATBELT_SYSTEM = ["/usr", "/bin", "/sbin", "/System", "/Library", "/private/etc", "/private/var/db",
                   "/private/var/select", "/dev", "/opt/homebrew"]


def safe_env(settings, extra: dict[str, str] | None = None) -> dict[str, str]:
    secret_vars = {p.api_key_env for p in settings.llm.providers if p.api_key_env}
    env = {
        k: v for k, v in os.environ.items()
        if k not in secret_vars and not k.startswith("HARNESS_") and "API_KEY" not in k.upper()
    }
    env.setdefault("LANG", "C.UTF-8")
    env.update(extra or {})
    return env


def _real(path: str) -> str:
    return os.path.realpath(path)


def _sb_str(path: str) -> str:
    """Seatbelt profil metnine güvenle gömülecek yol."""
    if any(c in path for c in '"\\\n\r\0'):
        raise ValueError(f"sandbox profiline yazılamayacak karakter içeren yol: {path!r}")
    return f'"{path}"'


def seatbelt_profile(binds: list[tuple[str, bool]], extra_read: list[str], allow_network: bool) -> str:
    """Okuma: yalnızca sistem yolları + izinli kökler. Yazma: yalnızca yazılabilir kökler + cihaz dosyaları."""
    reads = [*SEATBELT_SYSTEM, *extra_read, *(p for p, _ in binds)]
    writes = [p for p, w in binds if w]
    lines = [
        "(version 1)", "(allow default)",
        "(deny file-read-data)",
        "(allow file-read-data " + " ".join(f"(subpath {_sb_str(_real(p))})" for p in reads)
        + ' (literal "/") (literal "/private") (literal "/private/var"))',
        "(deny file-write*)",
        "(allow file-write* " + " ".join(f"(subpath {_sb_str(_real(p))})" for p in writes)
        + ' (literal "/dev/null") (literal "/dev/tty") (literal "/dev/dtracehelper")'
        + ' (regex #"^/dev/fd/") (regex #"^/dev/ttys[0-9]*$"))',
    ]
    if not allow_network:
        lines.append("(deny network*)")
    return "\n".join(lines) + "\n"


def bwrap_args(binds: list[tuple[str, bool]], extra_read: list[str], cwd: str, allow_network: bool,
               exists=os.path.exists, islink=os.path.islink, readlink=os.readlink) -> list[str]:
    """Boş bir kök üzerine yalnızca sistem yollarını (salt okunur) ve izinli kökleri bağlayan bwrap argümanları."""
    args = ["bwrap", "--die-with-parent", "--new-session"]
    for path in BWRAP_SYSTEM:
        if islink(path):
            args += ["--symlink", readlink(path), path]
        elif exists(path):
            args += ["--ro-bind", path, path]
    for path in extra_read:
        if exists(path):
            args += ["--ro-bind", path, path]
    args += ["--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp"]
    for path, writable in binds:
        args += ["--bind" if writable else "--ro-bind", path, path]
    args += ["--chdir", cwd]
    if not allow_network:
        args.append("--unshare-net")
    return args + ["--"]


class Sandbox:
    def __init__(self, ctx) -> None:
        self.ctx = ctx
        cfg = ctx.settings.sandbox
        self.allow_network = cfg.allow_network
        self.extra_read = [_real(os.path.expanduser(p)) for p in cfg.extra_read_paths]
        self.requested = cfg.mode
        self.mode = self._resolve(cfg.mode)

    @staticmethod
    def _resolve(mode: str) -> str:
        if mode == "bwrap":
            if not shutil.which("bwrap"):
                raise RuntimeError("sandbox.mode=bwrap ama 'bwrap' bulunamadı (bubblewrap paketini kurun)")
            return "bwrap"
        if mode == "seatbelt":
            if not (sys.platform == "darwin" and shutil.which("sandbox-exec")):
                raise RuntimeError("sandbox.mode=seatbelt ama bu sistemde 'sandbox-exec' (macOS) yok")
            return "seatbelt"
        if mode == "auto":
            if shutil.which("bwrap"):
                return "bwrap"
            if sys.platform == "darwin" and shutil.which("sandbox-exec"):
                return "seatbelt"
            log.warning("sandbox.mode=auto ama bwrap/sandbox-exec bulunamadı: bash KISITSIZ çalışacak; "
                        "gözetimsiz (zamanlanmış/API) ajanlara bash verilmeyecek")
            return "none"
        return "none"

    @property
    def confined(self) -> bool:
        return self.mode != "none"

    def wrap(self, argv: list[str], cwd: Path, binds: list[tuple[str, bool]] | None = None,
             allow_network: bool | None = None) -> list[str]:
        """binds: (yol, yazılabilir) — ajanın izinli kökleri (ilki çalışma dizini).

        ``allow_network``: verilirse genel ``sandbox.allow_network`` yerine bu kullanılır (ör. MCP stdio sunucuları)."""
        if not self.confined:
            return argv
        net = self.allow_network if allow_network is None else allow_network
        roots = [(_real(p), w) for p, w in (binds or [(str(cwd), True)])]
        if self.mode == "seatbelt":
            return ["sandbox-exec", "-p", seatbelt_profile(roots, self.extra_read, net), *argv]
        return bwrap_args(roots, self.extra_read, _real(str(cwd)), net) + argv


class Shell:
    def __init__(self, ctx, sandbox: Sandbox) -> None:
        self.ctx = ctx
        self.sandbox = sandbox

    async def run(self, command: str, cwd: Path, *, timeout: float = 120.0,
                  binds: list[tuple[str, bool]] | None = None) -> dict[str, Any]:
        bash = find_bash()
        if bash is None:                               # yalnızca Windows'ta olabilir (Git Bash yok)
            return {"exit_code": 127, "output": BASH_MISSING, "timed_out": False}
        argv = self.sandbox.wrap([bash, "-c", command], cwd, binds)
        extra: dict[str, str] = {}
        if self.sandbox.confined:                      # ev dizini ve geçici dizin, izinli çalışma dizinine alınır
            home = Path(binds[0][0] if binds else cwd)
            tmp = home / ".tmp"
            tmp.mkdir(exist_ok=True)
            extra = {"HOME": str(home), "TMPDIR": str(tmp)}
        proc = await asyncio.create_subprocess_exec(
            *argv, cwd=str(cwd), env=safe_env(self.ctx.settings, extra),
            stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT, **new_group_kwargs(),
        )
        chunks: list[bytes] = []
        size = 0
        truncated = False

        async def read() -> None:
            nonlocal size, truncated
            assert proc.stdout is not None
            while True:
                block = await proc.stdout.read(65536)
                if not block:
                    break
                if size < MAX_OUTPUT:
                    chunks.append(block[: MAX_OUTPUT - size])
                    size += len(block)
                else:
                    truncated = True

        timed_out = False
        try:
            await asyncio.wait_for(asyncio.gather(read(), proc.wait()), timeout)
        except TimeoutError:
            timed_out = True
            _kill_group(proc)
            await proc.wait()
        except asyncio.CancelledError:
            _kill_group(proc)
            with contextlib.suppress(Exception):
                await asyncio.wait_for(proc.wait(), 5)
            raise
        output = b"".join(chunks).decode("utf-8", "replace")
        if truncated or size > MAX_OUTPUT:
            output += "\n... [çıktı kesildi]"
        return {"exit_code": proc.returncode, "output": output, "timed_out": timed_out}


def _kill_group(proc: asyncio.subprocess.Process) -> None:
    kill_tree(proc)


async def apply(ctx, config) -> None:
    sandbox = Sandbox(ctx)
    await ctx.provide("sandbox", sandbox)
    await ctx.provide("shell", Shell(ctx, sandbox))
