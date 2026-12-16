"""İşletim sistemi farkları (Windows desteği) tek yerde.

Linux/macOS'ta buradaki her yardımcı, önceden kodun içinde doğrudan yapılan işi aynen yapar (davranış değişmez).
Windows'ta:
- bash olarak Git for Windows'un bash'i kullanılır (``C:\\Windows\\System32\\bash.exe`` WSL başlatıcısıdır, seçilmez).
  ``HARNESS_BASH`` ortam değişkeniyle tam yol verilebilir.
- ``claude``/``npx`` gibi komutlar çoğunlukla ``.cmd`` dosyasıdır; çalıştırmadan önce PATH'te tam yola çevrilir.
- Süreç grubu yerine süreç ağacı ``taskkill /T`` ile sonlandırılır.
- POSIX sinyal işleyicisi (``loop.add_signal_handler``) olmadığından ``signal.signal`` kullanılır.
- Dosya izinleri (``chmod 0o600``) Windows'ta yalnızca salt okunur bayrağını etkiler; gizli dosyaları NTFS izinleri korur.
"""
from __future__ import annotations

import asyncio
import contextlib
import os
import shutil
import signal
import subprocess
import sys
from collections.abc import Callable
from functools import lru_cache
from pathlib import Path

IS_WINDOWS = sys.platform == "win32"

# os.O_NOFOLLOW Windows'ta yok; orada sembolik bağlantı kontrolü ayrıca yapılır
O_NOFOLLOW: int = getattr(os, "O_NOFOLLOW", 0)
O_BINARY: int = getattr(os, "O_BINARY", 0)


# ----------------------------------------------------------------- bash
def _is_wsl_launcher(path: str) -> bool:
    """System32\\bash.exe ve WindowsApps\\bash.exe WSL'yi açar (farklı dosya sistemi görünümü); kullanılmaz."""
    low = os.path.normcase(path)
    windir = os.path.normcase(os.environ.get("SystemRoot", r"C:\Windows"))
    return low.startswith(windir + os.sep) or (os.sep + "windowsapps" + os.sep) in low


def _git_bash_candidates() -> list[Path]:
    out: list[Path] = []
    git = shutil.which("git")
    if git:                                  # ...\Git\cmd\git.exe ya da ...\Git\mingw64\bin\git.exe
        for parent in list(Path(git).resolve().parents)[:3]:
            out.append(parent / "bin" / "bash.exe")
    for env in ("ProgramFiles", "ProgramW6432", "ProgramFiles(x86)", "LOCALAPPDATA"):
        base = os.environ.get(env)
        if base:
            out.append(Path(base) / "Git" / "bin" / "bash.exe")
            out.append(Path(base) / "Programs" / "Git" / "bin" / "bash.exe")
    return out


@lru_cache(maxsize=1)
def find_bash() -> str | None:
    """bash'in tam yolu. POSIX'te her zaman ``/bin/bash``; Windows'ta Git Bash (bulunamazsa None)."""
    if not IS_WINDOWS:
        return "/bin/bash"
    override = os.environ.get("HARNESS_BASH")
    if override:
        return override if os.path.isfile(override) else None
    for cand in _git_bash_candidates():
        if cand.is_file():
            return str(cand)
    found = shutil.which("bash")
    if found and not _is_wsl_launcher(found):
        return found
    return None


@lru_cache(maxsize=1)
def git_bash_root() -> str | None:
    """Windows'ta Git Bash'in kök klasörü (bash'teki ``/`` buraya karşılık gelir). POSIX'te None."""
    if not IS_WINDOWS:
        return None
    bash = find_bash()
    if not bash:
        return None
    p = Path(bash).resolve().parent                 # ...\Git\bin  ya da  ...\Git\usr\bin
    if p.name.lower() == "bin" and p.parent.name.lower() == "usr":
        p = p.parent
    return str(p.parent) if p.name.lower() == "bin" else None


BASH_MISSING = ("bash bulunamadı. Windows'ta Git for Windows kurun (https://git-scm.com/download/win) "
                "ya da HARNESS_BASH ortam değişkenine bash.exe'nin tam yolunu verin")


# ----------------------------------------------------------------- komutlar ve süreçler
def resolve_command(cmd: str) -> str:
    """Windows'ta ``claude`` → ``C:\\...\\claude.cmd`` (CreateProcess .cmd uzantısını kendisi aramaz). POSIX'te aynen."""
    if not IS_WINDOWS or not cmd:
        return cmd
    return shutil.which(cmd) or cmd


def new_group_kwargs() -> dict:
    """Alt süreci kendi grubunda başlatma argümanları (zaman aşımında tüm ağaç sonlandırılabilsin)."""
    if IS_WINDOWS:
        return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW}
    return {"start_new_session": True}


def kill_tree(proc: asyncio.subprocess.Process) -> None:
    """Süreci ve başlattığı alt süreçleri sonlandırır."""
    if IS_WINDOWS:
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True, timeout=10,
                           creationflags=subprocess.CREATE_NO_WINDOW)
        with contextlib.suppress(ProcessLookupError, OSError):
            proc.kill()
        return
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(proc.pid, signal.SIGKILL)


# ----------------------------------------------------------------- sunucu yaşam döngüsü
def install_stop_handlers(loop: asyncio.AbstractEventLoop, stop: Callable[[], None]) -> None:
    """SIGINT/SIGTERM (Windows'ta ayrıca Ctrl+Break) gelince ``stop`` çağrılır."""
    if not IS_WINDOWS:
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(sig, stop)
        return
    def handler(*_) -> None:
        with contextlib.suppress(RuntimeError):          # döngü kapandıysa
            loop.call_soon_threadsafe(stop)

    for name in ("SIGINT", "SIGTERM", "SIGBREAK"):
        sig = getattr(signal, name, None)
        if sig is not None:
            signal.signal(sig, handler)


def restart_process(args: list[str]) -> None:
    """Sunucuyu aynı argümanlarla yeniden başlatır.

    POSIX: ``os.execv`` (aynı PID). Windows'ta execv yeni bir süreç açıp eskisini kapatır; konsol ve servis
    yöneticisi (NSSM vb.) bağlantıyı kaybeder. Bu yüzden yeni sunucu alt süreç olarak başlatılır, bu süreç onun
    bitmesini bekleyip aynı çıkış koduyla çıkar.
    """
    argv = [sys.executable, "-m", "harness", *args]
    if not IS_WINDOWS:
        os.execv(sys.executable, argv)
    proc = subprocess.Popen(argv)
    while True:
        try:
            raise SystemExit(proc.wait())
        except KeyboardInterrupt:
            continue                     # Ctrl+C alt sürece de ulaşır; onun düzgün kapanmasını bekle
