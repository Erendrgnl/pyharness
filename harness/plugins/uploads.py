"""Dosya yükleme (ctx.uploads): sohbetteki ataç düğmesi yüklenen dosyayı kullanıcının çalışma dizinine koyar.

Dosyalar ``<çalışma dizini>/<subdir>/`` altına (varsayılan ``uploads/``) yazılır; ajan onları normal dosya
araçlarıyla okur. Çalışma dizini kullanıcı başınadır (``workspace.per_user``), oturum başına değildir.

Güvenlik: yalnızca oturum açmış kullanıcı (çerez + ``X-Harness: 1``) kendi dizinine yazar. Dosya adı
temizlenir (yol bileşeni, denetim karakteri, baştaki nokta atılır); var olan dosyanın üzerine yazılmaz, çakışmada
``ad (1).uzantı`` verilir. ``uploads`` klasörü sembolik bağlantıysa (ajan çalışma dizininde oluşturmuş olabilir)
yükleme reddedilir; dosya geçici adla yazılıp ``link`` ile yerine konur, bu da sembolik bağlantıyı izlemez.
Boyut (``max_mb``) ve kullanıcı başına klasör toplamı (``user_quota_mb``) sınırlıdır.
"""
from __future__ import annotations

import os
import re
import secrets
import unicodedata
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field, field_validator
from starlette.requests import Request
from starlette.responses import JSONResponse

from harness.compat import O_BINARY, O_NOFOLLOW

name = "uploads"
inject = ("http", "gateway", "workspace")

CHUNK_LIMIT_MSG = "dosya çok büyük"


class Config(BaseModel):
    max_mb: int = Field(25, ge=1)
    user_quota_mb: int = Field(1024, ge=1)
    subdir: str = "uploads"

    @field_validator("subdir")
    @classmethod
    def _subdir(cls, v: str) -> str:
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", v):
            raise ValueError("subdir yalnızca harf, rakam, - ve _ içerebilir")
        return v


def safe_name(raw: str | None) -> str:
    """Tarayıcının verdiği dosya adını güvenli, düz bir ada çevirir."""
    n = unicodedata.normalize("NFC", (raw or "").replace("\\", "/").split("/")[-1])
    n = "".join(c for c in n if c.isprintable() and c not in '<>:"|?*').strip().lstrip(".").strip()
    if len(n) > 120:
        stem, dot, ext = n.rpartition(".")
        n = (stem[:100] + dot + ext[:15]) if dot and len(ext) <= 15 else n[:120]
    return n or "dosya"


def unique_target(directory: Path, filename: str) -> list[Path]:
    """Sırayla denenecek adaylar: ad, ad (1), ad (2) …"""
    stem, dot, ext = filename.rpartition(".")
    if not dot or not stem:
        stem, ext, dot = filename, "", ""
    return [directory / filename] + [directory / f"{stem} ({i}){dot}{ext}" for i in range(1, 200)]


class Uploads:
    def __init__(self, ctx, config: Config) -> None:
        self.ctx = ctx
        self.config = config
        self.max_bytes = config.max_mb * 1_000_000
        self.quota = config.user_quota_mb * 1_000_000

    def target_dir(self, uid: int) -> Path:
        ws = self.ctx.workspace.for_user(uid)
        d = ws / self.config.subdir
        if d.is_symlink() or d.is_junction() or (d.exists() and not d.is_dir()):
            raise ValueError(f"'{self.config.subdir}' çalışma dizininde sembolik bağlantı ya da dosya; yükleme reddedildi")
        d.mkdir(exist_ok=True)
        if d.resolve().parent != ws:
            raise ValueError("yükleme klasörü çalışma dizininin dışına çözülüyor; reddedildi")
        return d

    @staticmethod
    def used(d: Path) -> int:
        total = 0
        with os.scandir(d) as it:
            for e in it:
                if e.is_file(follow_symlinks=False):
                    total += e.stat(follow_symlinks=False).st_size
        return total

    async def save(self, uid: int, raw_name: str | None, chunks, declared: int | None) -> dict[str, Any]:
        if declared is not None and declared > self.max_bytes:
            raise OverflowError(f"{CHUNK_LIMIT_MSG} (en fazla {self.config.max_mb} MB)")
        d = self.target_dir(uid)
        room = self.quota - self.used(d)
        if room <= 0 or (declared is not None and declared > room):
            raise OverflowError(f"yükleme klasörü kotası dolu ({self.config.user_quota_mb} MB)")
        tmp = d / f".yukleniyor-{secrets.token_hex(6)}"
        size = 0
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | O_NOFOLLOW | O_BINARY, 0o600)
        try:
            with os.fdopen(fd, "wb") as f:
                async for chunk in chunks:
                    size += len(chunk)
                    if size > self.max_bytes:
                        raise OverflowError(f"{CHUNK_LIMIT_MSG} (en fazla {self.config.max_mb} MB)")
                    if size > room:
                        raise OverflowError(f"yükleme klasörü kotası dolu ({self.config.user_quota_mb} MB)")
                    f.write(chunk)
            for cand in unique_target(d, safe_name(raw_name)):
                try:
                    os.link(tmp, cand)       # var olanın üzerine yazmaz, sembolik bağlantıyı izlemez
                except FileExistsError:
                    continue
                os.chmod(cand, 0o644)
                return {"path": f"{self.config.subdir}/{cand.name}", "name": cand.name, "size": size}
            raise ValueError("uygun dosya adı bulunamadı")
        finally:
            tmp.unlink(missing_ok=True)


async def apply(ctx, config: Config) -> None:
    svc = Uploads(ctx, config)
    await ctx.provide("uploads", svc)

    async def handle(request: Request) -> JSONResponse:
        def fail(msg: str, status: int, code: str) -> JSONResponse:
            return JSONResponse({"ok": False, "error": {"code": code, "message": msg}}, status_code=status)

        user = await ctx.gateway.current_user(request)
        if user is None:
            return fail("oturum açılmamış", 401, "unauthorized")
        if request.headers.get("x-harness") != "1":
            return fail("CSRF başlığı eksik", 403, "forbidden")
        declared = request.headers.get("content-length")
        try:
            res = await svc.save(user["id"], request.query_params.get("name"), request.stream(),
                                 int(declared) if declared and declared.isdigit() else None)
        except OverflowError as exc:
            return fail(str(exc), 413, "too_large")
        except ValueError as exc:
            return fail(str(exc), 400, "bad_request")
        return JSONResponse({"ok": True, "result": res})

    ctx.effect(ctx.http.route("/api/upload", handle, methods=["POST"]))
