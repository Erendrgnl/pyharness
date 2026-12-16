"""Dosya sunumu: sohbette görsel, video, kod, belge ve HTML önizlemesi.

- ``GET /files/{oturum}?p=<yol>``: oturumun erişebildiği bir dosyayı sunar (çerezle giriş şart).
  Yol, ajanın dosya araçlarıyla aynı kurallara tabidir (çalışma dizini + oturumda verilen izinler;
  harness veri dizini ve sistem dizinleri hiçbir zaman). HTML ve SVG dosyaları ``sandbox``
  CSP'siyle sunulur; arayüz uygulamasının çerezlerine ve API'sine erişemezler.
- ``files.info`` RPC: dosyanın türü, boyutu ve URL'si (arayüzün hangi görüntüleyiciyi seçeceği için).
- ``present_file`` aracı: ajan, kullanıcıya göstermek istediği dosyayı sohbete kart olarak koyar.
"""
from __future__ import annotations

import mimetypes
from pathlib import Path
from typing import Any
from urllib.parse import quote

from pydantic import BaseModel, Field
from starlette.requests import Request
from starlette.responses import FileResponse, PlainTextResponse, Response

from harness.plugins.gateway import RpcError
from harness.plugins.tools import ToolExecution, ToolResult, add_tool, tool

name = "files"
inject = ("tools", "access", "http", "gateway", "auth", "agents", "system_prompt")

# uzantı → (görüntüleyici türü, MIME). Listede olmayan dosyalar "binary" sayılır, indirilir.
KINDS: dict[str, str] = {}
for _ext in ("png jpg jpeg gif webp avif bmp ico svg").split():
    KINDS[_ext] = "image"
for _ext in ("mp4 webm mov m4v ogv").split():
    KINDS[_ext] = "video"
for _ext in ("mp3 wav ogg oga m4a flac aac").split():
    KINDS[_ext] = "audio"
KINDS.update({"pdf": "pdf", "docx": "docx", "pptx": "pptx", "xlsx": "xlsx", "xlsm": "xlsx",
              "csv": "table", "tsv": "table", "html": "html", "htm": "html", "md": "markdown",
              "markdown": "markdown", "mmd": "mermaid", "mermaid": "mermaid"})
for _ext in ("py js mjs ts tsx jsx json yaml yml toml ini cfg conf txt log sh bash zsh sql css scss xml "
             "c h cpp hpp cc java kt go rs rb php swift lua r pl diff patch tex env gitignore "
             "dockerfile makefile gradle properties vue svelte").split():
    KINDS.setdefault(_ext, "code")

MIME_FIX = {
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "svg": "image/svg+xml", "webm": "video/webm", "mp4": "video/mp4", "mov": "video/quicktime",
    "md": "text/markdown; charset=utf-8", "csv": "text/csv; charset=utf-8",
    "html": "text/html; charset=utf-8", "htm": "text/html; charset=utf-8",
}
TEXT_KINDS = {"code", "markdown", "table", "mermaid"}
# tarayıcıda satır içi açılmasında sakınca olmayanlar; diğerleri indirme olarak sunulur
INLINE_KINDS = {"image", "video", "audio", "pdf", "html", "code", "markdown", "table", "mermaid"}
SANDBOX_CSP = ("sandbox allow-scripts; default-src 'none'; script-src 'unsafe-inline'; "
               "style-src 'unsafe-inline'; img-src data: blob:; media-src data: blob:; font-src data:")


def classify(path: Path) -> tuple[str, str]:
    ext = path.suffix.lower().lstrip(".") or path.name.lower().lstrip(".")
    kind = KINDS.get(ext, "binary")
    mime = MIME_FIX.get(ext) or mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    if kind in TEXT_KINDS and "charset" not in mime:
        mime = "text/plain; charset=utf-8"
    return kind, mime


def file_url(session_id: str, path: Path | str) -> str:
    return f"/files/{session_id}?p={quote(str(path), safe='')}"


class PresentArgs(BaseModel):
    path: str = Field(description="Gösterilecek dosyanın yolu (çalışma dizinine göre ya da izin verilmiş mutlak yol)")
    title: str = Field("", description="Karta yazılacak kısa başlık (boşsa dosya adı)")


async def apply(ctx, config) -> None:
    gw, auth, access = ctx.gateway, ctx.auth, ctx.access

    async def resolve_for(user: dict[str, Any], session_id: str, raw: str) -> tuple[Any, Path]:
        s = await ctx.sessions.get(session_id)
        if s is None or s.owner_id != user["id"]:
            raise RpcError("oturum bulunamadı", "not_found", 404)
        agent = await ctx.agents.open(session_id)
        if agent is None:
            raise RpcError("oturum bulunamadı", "not_found", 404)
        try:
            p = access.normalize(agent, raw)
        except (OSError, RuntimeError, ValueError):
            raise RpcError("geçersiz yol", "bad_request", 400) from None
        if not access.allowed(agent, p, False):
            # aynı yanıt: dosya yok ile izin yok ayırt edilemesin
            raise RpcError("dosya bulunamadı ya da erişim izni yok", "not_found", 404)
        if not p.is_file():
            raise RpcError("dosya bulunamadı ya da erişim izni yok", "not_found", 404)
        return agent, p

    def describe(session_id: str, agent, p: Path) -> dict[str, Any]:
        kind, mime = classify(p)
        return {"path": str(p), "name": p.name, "display": access.display(agent, p), "size": p.stat().st_size,
                "kind": kind, "mime": mime, "url": file_url(session_id, p)}

    async def serve(request: Request) -> Response:
        user = await gw.current_user(request)
        if user is None:
            return PlainTextResponse("oturum açılmamış", status_code=401)
        raw = request.query_params.get("p", "")
        try:
            _agent, p = await resolve_for(user, request.path_params["sid"], raw)
        except RpcError as exc:
            return PlainTextResponse(str(exc), status_code=exc.status)
        kind, mime = classify(p)
        download = request.query_params.get("dl") == "1" or kind not in INLINE_KINDS
        resp = FileResponse(p, media_type=mime, filename=p.name if download else None,
                            content_disposition_type="attachment" if download else "inline")
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["Cache-Control"] = "private, no-cache"
        resp.headers["Referrer-Policy"] = "no-referrer"
        if kind == "html" or p.suffix.lower() == ".svg":
            resp.headers["Content-Security-Policy"] = SANDBOX_CSP
        elif kind != "pdf":
            resp.headers["Content-Security-Policy"] = "sandbox; default-src 'none'"
        return resp

    ctx.effect(ctx.http.route("/files/{sid}", serve, methods=["GET", "HEAD"]))

    async def files_info(user, session_id: str, path: str) -> dict[str, Any]:
        agent, p = await resolve_for(user, session_id, path)
        return describe(session_id, agent, p)

    ctx.effect(gw.expose("files", {"info": files_info}))

    # ---------------------------------------------------------------- araç
    @tool(description=(
        "Bir dosyayı kullanıcıya sohbet içinde gösterir: görsel ve video oynatılır, kod renklendirilir, "
        "docx, pptx, xlsx, pdf ve html dosyaları web arayüzünde açılır. Dosyayı oluşturduktan sonra "
        "kullanıcının görmesini istiyorsan bunu çağır; yolu yalnızca metin olarak yazmak yeterli değildir."),
        read_only=True)
    async def present_file(ex: ToolExecution, args: PresentArgs) -> ToolResult:
        agent = ex.agent
        p = await access.resolve(ex, args.path, write=False)
        if not p.is_file():
            raise FileNotFoundError(f"dosya bulunamadı: {access.display(agent, p)}")
        note = ""
        if not access.allowed(agent, p, False):
            # "sadece bu işlem" onayı verilmiş: tarayıcının dosyayı yükleyebilmesi için yalnızca bu dosyaya okuma izni yaz
            await access.grant(agent, str(p), False, by="present_file")
            note = " (bu dosya için oturum boyunca okuma izni verildi)"
        info = describe(agent.session.id, agent, p)
        info["title"] = args.title or p.name
        return ToolResult(f"{info['display']} kullanıcıya gösterildi ({info['kind']}, {info['size']} bayt){note}.",
                          meta={"present": info})

    add_tool(ctx, present_file)

    def section(agent) -> str:
        return (
            "# Sohbette gösterim\n"
            "- Kullanıcı sohbeti zengin biçimde görür: Markdown, tablo, sözdizimi renkli kod, "
            "```mermaid``` diyagramları.\n"
            "- Görsel/video göstermek için Markdown söz dizimini kullan: `![açıklama](yol/resim.png)`; "
            "video için aynı söz dizimi (`![](klip.mp4)`) oynatıcı açar.\n"
            "- Oluşturduğun docx, pptx, xlsx, pdf, html, görsel veya video dosyalarını `present_file` ile göster; "
            "kullanıcı bunları web arayüzünde önizler ve indirir (düzenleme yalnızca senin araçlarınla olur). "
            "Önizlenemeyen dosyaları (zip, ikili veri) yalnızca indirtmek için `send_file` kullan.\n"
            "- Uzun kod için dosyaya yaz ve `present_file` kullan; kısa parçaları ```dil bloğuyla ver."
        )

    ctx.effect(ctx.system_prompt.section("files", section, order=20))
    await ctx.provide("files_ready", True)
