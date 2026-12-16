"""Dosya araçları: read_file, list_dir, find_files, grep, write_file, edit_file.

Yollar çalışma dizinine göredir; çalışma dizini dışındaki mutlak yollar için
``ctx.access`` kullanıcıdan izin ister (oturum bazında, okuma/yazma ayrı).
"""
from __future__ import annotations

import asyncio
import fnmatch
import os
import re
from pathlib import Path

from pydantic import BaseModel, Field

from harness.plugins.tools import ToolExecution, add_tool, tool

name = "tool_fs"
inject = ("tools", "workspace", "access")

SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", ".mypy_cache"}


async def _resolve(ex: ToolExecution, path: str, *, write: bool = False) -> Path:
    return await ex.agent.ctx.access.resolve(ex, path or ".", write=write)


def _show(ex: ToolExecution, p: Path) -> str:
    return ex.agent.ctx.access.display(ex.agent, p)


def _visible(ex: ToolExecution, p: Path) -> bool:
    """Dizin taramalarında yalnızca ajanın izinli köklerine çözülen yolları göster.

    ``p`` gerçek yola (sembolik bağlantılar çözülmüş) çevrilir; çalışma dizininde duran ama dışarıyı gösteren bir
    bağlantı (ör. bash ile oluşturulmuş ``ln -s /etc/passwd x``) listelenmez, aranmaz, içeriği okunmaz.
    """
    access = ex.agent.ctx.access
    try:
        real = p.resolve()
    except OSError:
        return False
    roots = ex.meta.get("_roots")                      # araç çağrısı başına bir kez hesaplanır ("_" ile başlayan meta günlüğe yazılmaz)
    if roots is None:
        roots = ex.meta["_roots"] = [r.resolve() for r, _ in access.roots(ex.agent)]
    return access.protected_reason(ex.agent, real) is None and any(real == r or r in real.parents for r in roots)


class ReadArgs(BaseModel):
    path: str = Field(description="Dosya yolu: çalışma dizinine göre ya da izin verilmiş mutlak yol")
    offset: int = Field(0, ge=0, description="Başlangıç satırı (0 tabanlı)")
    limit: int = Field(400, ge=1, le=5000, description="En fazla satır sayısı")


@tool(description="Bir metin dosyasını satır numaralarıyla okur.", read_only=True)
async def read_file(ex: ToolExecution, args: ReadArgs) -> str:
    p = await _resolve(ex, args.path)
    text = await asyncio.to_thread(p.read_text, encoding="utf-8", errors="replace")
    lines = text.splitlines()
    part = lines[args.offset: args.offset + args.limit]
    body = "\n".join(f"{i + args.offset + 1:>6}\t{line}" for i, line in enumerate(part))
    more = len(lines) - (args.offset + len(part))
    if more > 0:
        body += f"\n... ({more} satır daha; offset={args.offset + len(part)} ile devam edin)"
    return body or "(boş dosya)"


class ListArgs(BaseModel):
    path: str = Field(".", description="Dizin yolu")


@tool(description="Bir dizinin içeriğini listeler.", read_only=True)
async def list_dir(ex: ToolExecution, args: ListArgs) -> str:
    p = await _resolve(ex, args.path)

    def go() -> str:
        rows = []
        for entry in sorted(p.iterdir(), key=lambda e: (not e.is_dir(), e.name)):
            if not _visible(ex, entry.resolve()):
                continue
            if entry.is_dir():
                rows.append(f"{entry.name}/")
            else:
                rows.append(f"{entry.name}  ({entry.stat().st_size} B)")
        return "\n".join(rows) or "(boş dizin)"

    return await asyncio.to_thread(go)


class FindArgs(BaseModel):
    pattern: str = Field(description="Glob deseni, örn. **/*.py")
    path: str = Field(".", description="Aramanın başlayacağı dizin")


@tool(description="Glob desenine uyan dosyaları bulur.", read_only=True)
async def find_files(ex: ToolExecution, args: FindArgs) -> str:
    base = await _resolve(ex, args.path)

    def go() -> str:
        out = []
        for p in base.glob(args.pattern):
            if any(part in SKIP_DIRS for part in p.parts) or not _visible(ex, p.resolve()):
                continue
            out.append(_show(ex, p))
            if len(out) >= 500:
                out.append("... (500 sonuçta kesildi)")
                break
        return "\n".join(out) or "eşleşme yok"

    return await asyncio.to_thread(go)


class GrepArgs(BaseModel):
    pattern: str = Field(description="Python düzenli ifadesi")
    path: str = Field(".", description="Dizin ya da dosya")
    glob: str = Field("*", description="Dosya adı filtresi, örn. *.py")
    ignore_case: bool = False


@tool(description="Dosya içeriklerinde düzenli ifade arar.", read_only=True)
async def grep(ex: ToolExecution, args: GrepArgs) -> str:
    base = await _resolve(ex, args.path)
    rx = re.compile(args.pattern, re.IGNORECASE if args.ignore_case else 0)

    def go() -> str:
        files = [base] if base.is_file() else []
        if not files:
            for root, dirs, names in os.walk(base):
                dirs[:] = [d for d in dirs if d not in SKIP_DIRS and _visible(ex, (Path(root) / d).resolve())]
                files.extend(Path(root) / n for n in names if fnmatch.fnmatch(n, args.glob))
        hits = []
        for f in files:
            if not _visible(ex, f):                       # dışarı işaret eden dosya bağlantıları okunmaz
                continue
            try:
                with f.open(encoding="utf-8", errors="strict") as fh:
                    for no, line in enumerate(fh, 1):
                        if rx.search(line):
                            hits.append(f"{_show(ex, f)}:{no}: {line.rstrip()[:300]}")
                            if len(hits) >= 300:
                                return "\n".join(hits) + "\n... (300 sonuçta kesildi)"
            except (UnicodeDecodeError, OSError):
                continue
        return "\n".join(hits) or "eşleşme yok"

    return await asyncio.to_thread(go)


class WriteArgs(BaseModel):
    path: str
    content: str


@tool(description="Dosya oluşturur ya da tamamen üzerine yazar. Gerekli dizinler oluşturulur.")
async def write_file(ex: ToolExecution, args: WriteArgs) -> str:
    p = await _resolve(ex, args.path, write=True)

    def go() -> None:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(args.content, encoding="utf-8", newline="\n")     # Windows'ta da LF (CRLF'ye çevirme)

    await asyncio.to_thread(go)
    return f"{_show(ex, p)} yazıldı ({len(args.content)} karakter)."


class EditArgs(BaseModel):
    path: str
    old_text: str = Field(description="Değiştirilecek metin; dosyada birebir bulunmalı")
    new_text: str
    replace_all: bool = False


@tool(description="Dosyada metin değiştirir. old_text tek olmalı (replace_all=false iken).")
async def edit_file(ex: ToolExecution, args: EditArgs) -> str:
    p = await _resolve(ex, args.path, write=True)
    text = await asyncio.to_thread(p.read_text, encoding="utf-8")
    count = text.count(args.old_text)
    if count == 0:
        raise ValueError("old_text dosyada bulunamadı")
    if count > 1 and not args.replace_all:
        raise ValueError(f"old_text {count} kez geçiyor; daha fazla bağlam verin ya da replace_all=true kullanın")
    new = text.replace(args.old_text, args.new_text) if args.replace_all else text.replace(args.old_text, args.new_text, 1)
    await asyncio.to_thread(p.write_text, new, encoding="utf-8", newline="\n")
    return f"{_show(ex, p)} güncellendi ({count if args.replace_all else 1} değişiklik)."


async def apply(ctx, config) -> None:
    for t in (read_file, list_dir, find_files, grep, write_file, edit_file):
        add_tool(ctx, t)
