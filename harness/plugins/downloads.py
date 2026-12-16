"""Dosya indirme (ctx.downloads): ajanın sohbette sunduğu ya da yazdığı dosyayı kullanıcı indirir.

İki parça:

- ``send_file(path, note)`` aracı: ajan kullanıcıya teslim etmek istediği dosyayı (ör. yazdığı ya da betikle ürettiği rapor)
  sohbette indirme bağlantısı olarak sunar. Araç sonucunun ``meta.file`` alanı oturum günlüğüne yazılır,
  arayüz bunu bir indirme düğmesi olarak çizer (geçmiş oturumlarda da görünür).
- ``GET /api/download?session=<oturum>&path=<yol>`` rotası: dosyayı ``Content-Disposition: attachment`` ile verir.

Güvenlik: oturum açmış kullanıcı yalnızca **kendi** oturumu üzerinden, o oturumun ajanının *okuyabildiği* yollardan
indirebilir (çalışma dizini + oturuma verilmiş klasör izinleri; harness veri dizini ve sistem dizinleri
``access`` tarafından korunur, sembolik bağlantılar çözülüp kontrol edilir). Yanıt her zaman
``application/octet-stream`` + ``attachment`` + ``nosniff`` olur: yüklenen HTML tarayıcıda çalıştırılmaz.
Boyut ``max_mb`` ile sınırlıdır. Tek seferlik (oturum boyunca olmayan) okuma izni indirmeye yetmez.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse

from harness.plugins.tools import ToolExecution, add_tool, tool

name = "downloads"
inject = ("http", "gateway", "agents", "sessions", "access", "tools")


class Config(BaseModel):
    max_mb: int = Field(200, ge=1)


class Downloads:
    def __init__(self, ctx, config: Config) -> None:
        self.ctx = ctx
        self.max_bytes = config.max_mb * 1_000_000
        self.max_mb = config.max_mb

    def resolve(self, agent, raw: str) -> Path:
        """Ajanın okuyabildiği normal bir dosyayı döndürür; aksi halde hata."""
        access = self.ctx.access
        p = access.normalize(agent, raw)                    # sembolik bağlantılar çözülür
        if not access.allowed(agent, p, False):
            raise PermissionError("bu dosyaya erişim izni yok (çalışma dizini dışındaysa oturuma klasör izni ver)")
        if not p.is_file():
            raise FileNotFoundError("dosya bulunamadı")
        if p.stat().st_size > self.max_bytes:
            raise OverflowError(f"dosya çok büyük (en fazla {self.max_mb} MB indirilebilir)")
        return p


class SendArgs(BaseModel):
    path: str = Field(description="Kullanıcıya sunulacak dosyanın yolu (çalışma dizinine göre ya da izinli mutlak yol)")
    note: str = Field("", description="Dosyayı anlatan kısa not (kullanıcıya gösterilir)")


@tool(description="Bir dosyayı kullanıcıya sohbette indirme bağlantısı olarak sunar. Kullanıcıya bir dosya teslim "
                  "edeceksen (ör. ürettiğin rapor, dışa aktarım, arşiv) dosyayı yazdıktan sonra bunu çağır; "
                  "yalnızca yolunu söylemek indirilebilir yapmaz.", read_only=True)
async def send_file(ex: ToolExecution, args: SendArgs) -> str:
    svc: Downloads = ex.agent.ctx.downloads
    access = ex.agent.ctx.access
    p = await access.resolve(ex, args.path, write=False)    # çalışma dizini dışındaysa izin sorulur
    p = svc.resolve(ex.agent, str(p))
    size = p.stat().st_size
    ex.meta["file"] = {"path": access.display(ex.agent, p), "name": p.name, "size": size, "note": args.note[:300]}
    return f"'{p.name}' kullanıcıya indirme bağlantısı olarak sunuldu ({size} bayt)."


async def apply(ctx, config: Config) -> None:
    svc = Downloads(ctx, config)
    await ctx.provide("downloads", svc)
    add_tool(ctx, send_file)

    async def handle(request: Request):
        def fail(msg: str, status: int, code: str) -> JSONResponse:
            return JSONResponse({"ok": False, "error": {"code": code, "message": msg}}, status_code=status)

        user = await ctx.gateway.current_user(request)
        if user is None:
            return fail("oturum açılmamış", 401, "unauthorized")
        sid, raw = request.query_params.get("session"), request.query_params.get("path")
        if not sid or not raw:
            return fail("session ve path gerekli", 400, "bad_request")
        session = await ctx.sessions.get(sid)
        if session is None or session.owner_id != user["id"]:
            return fail("oturum bulunamadı", 404, "not_found")
        agent = await ctx.agents.open(sid)
        if agent is None:
            return fail("oturum bulunamadı", 404, "not_found")
        try:
            p = svc.resolve(agent, raw)
        except PermissionError as exc:
            return fail(str(exc), 403, "forbidden")
        except FileNotFoundError as exc:
            return fail(str(exc), 404, "not_found")
        except OverflowError as exc:
            return fail(str(exc), 413, "too_large")
        except OSError as exc:
            return fail(f"dosya okunamadı: {exc.strerror or exc}", 400, "bad_request")
        return FileResponse(p, filename=p.name, media_type="application/octet-stream",
                            headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"})

    ctx.effect(ctx.http.route("/api/download", handle, methods=["GET"]))
