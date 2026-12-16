"""Web arayüzü: statik dosyalar, giriş/çıkış ve arayüzün kullandığı RPC metotları.

Zamanlanmış görev, alt ajan ve eklenti metotları ilgili eklenti çalışmıyorsa
anlaşılır bir hata döndürür; arayüz o bölümü gizler.
"""
from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response
from starlette.staticfiles import StaticFiles

from harness.plugins.auth import COOKIE
from harness.plugins.gateway import RpcError, remote

name = "web_ui"
inject = ("gateway", "auth", "http", "agents", "sessions", "llm", "approval")

STATIC = Path(__file__).resolve().parent.parent / "static"


def _need(ctx, key: str, label: str):
    svc = ctx.get(key)
    if svc is None:
        raise RpcError(f"{label} eklentisi kapalı", "unavailable", 409)
    return svc


async def apply(ctx, config) -> None:
    gw, auth, http = ctx.gateway, ctx.auth, ctx.http
    settings = ctx.settings

    # ------------------------------------------------------------ rotalar
    def asset_version() -> str:
        # app.js / app.css değişince sürüm değişir; tarayıcı eski dosyayı kullanamaz
        mt = max((STATIC / f).stat().st_mtime_ns for f in ("app.js", "app.css"))
        return hashlib.sha1(str(mt).encode()).hexdigest()[:10]

    async def index(request: Request) -> Response:
        v = asset_version()
        html = (STATIC / "index.html").read_text(encoding="utf-8")
        html = html.replace("/static/app.js", f"/static/app.js?v={v}").replace("/static/app.css", f"/static/app.css?v={v}")
        resp = HTMLResponse(html)
        resp.headers["Cache-Control"] = "no-store"
        resp.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data: blob:; media-src 'self' blob:; font-src 'self' data: blob:; "
            "frame-src 'self'; worker-src 'self' blob:; connect-src 'self'; frame-ancestors 'none'"
        )
        resp.headers["X-Content-Type-Options"] = "nosniff"
        return resp

    async def login(request: Request) -> Response:
        try:
            body = await request.json()
            user = await auth.login(str(body.get("username", "")), str(body.get("password", "")),
                                    request.client.host if request.client else "?")
        except PermissionError as exc:
            return JSONResponse({"ok": False, "error": {"message": str(exc)}}, status_code=429)
        except Exception:
            return JSONResponse({"ok": False, "error": {"message": "geçersiz istek"}}, status_code=400)
        if user is None:
            return JSONResponse({"ok": False, "error": {"message": "kullanıcı adı ya da parola hatalı"}}, status_code=401)
        resp = JSONResponse({"ok": True})
        resp.set_cookie(COOKIE, auth.make_cookie(user), max_age=settings.server.session_days * 86400,
                        httponly=True, samesite="strict", secure=settings.server.secure_cookies, path="/")
        return resp

    async def logout(request: Request) -> Response:
        resp = JSONResponse({"ok": True})
        resp.delete_cookie(COOKIE, path="/")
        return resp

    ctx.effect(http.route("/", index, methods=["GET"]))
    ctx.effect(http.route("/auth/login", login, methods=["POST"]))
    ctx.effect(http.route("/auth/logout", logout, methods=["POST"]))
    static_app = StaticFiles(directory=STATIC)

    async def static_no_cache(scope, receive, send):
        # her yüklemede sunucuya sorulsun (değişmediyse 304 döner, hızlıdır)
        async def send_wrapper(message):
            if message["type"] == "http.response.start":
                headers = [(k, v) for k, v in message.get("headers", []) if k.lower() != b"cache-control"]
                headers.append((b"cache-control", b"no-cache"))
                message = {**message, "headers": headers}
            await send(message)
        await static_app(scope, receive, send_wrapper)

    ctx.effect(http.mount("/static", static_no_cache, name="static"))

    # ------------------------------------------------------------ yardımcılar
    async def own_session(user, sid: str):
        s = await ctx.sessions.get(sid)
        if s is None or s.owner_id != user["id"]:
            raise RpcError("oturum bulunamadı", "not_found", 404)
        return s

    async def own_agent(user, sid: str):
        await own_session(user, sid)
        return await ctx.agents.open(sid)

    # ------------------------------------------------------------ me
    async def me_get(user) -> dict[str, Any]:
        sched = ctx.get("scheduler")
        return {
            "user": user,
            "models": ctx.llm.models(),
            "default_model": ctx.llm.default_ref(),
            "default_mode": settings.agent.default_mode,
            "upload_max_bytes": getattr(ctx.get("uploads"), "max_bytes", 0),
            "features": {
                "uploads": ctx.get("uploads") is not None,
                "scheduler": sched is not None,
                "subagents": ctx.get("subagents") is not None,
                "access": ctx.get("access") is not None,
                "mcp": ctx.get("mcp") is not None,
                "files": ctx.get("files_ready") is not None,
                "projects": ctx.get("projects") is not None,
                "models": user["role"] == "admin" and ctx.get("model_admin") is not None,
                "skills": ctx.get("skills") is not None,
                "plugins": user["role"] == "admin" and ctx.get("plugin_manager") is not None,
            },
        }

    ctx.effect(gw.expose("me", {"get": me_get}))

    # ------------------------------------------------------------ sessions
    async def s_list(user) -> list[dict[str, Any]]:
        rows = [r for r in await ctx.sessions.list(user["id"]) if r.get("origin") != "project"]  # orkestratörler Projeler sayfasında
        for r in rows:
            a = ctx.agents.get(r["id"])
            r["status"] = a.status if a else "idle"
        return rows

    async def s_get(user, session_id: str, tail: int = 150) -> dict[str, Any]:
        """Oturumun son ``tail`` olayı (kırpılmış). Daha eskiler ``events`` ile sayfalanır."""
        s = await own_session(user, session_id)
        agent = ctx.agents.get(session_id)
        total = len(s.events)
        start = max(0, total - tail) if tail > 0 else 0
        return {
            "meta": {**s.meta, "status": agent.status if agent else "idle"},
            "events": s.slim(start),
            "start": start,
            "total": total,
            "children": await ctx.sessions.children(session_id),
        }

    async def s_events(user, session_id: str, start: int = 0, end: int | None = None) -> list[dict[str, Any]]:
        s = await own_session(user, session_id)
        return s.slim(start)[: (end - start) if end is not None else None]

    async def s_event(user, session_id: str, seq: int) -> dict[str, Any]:
        """Tek bir olayın kırpılmamış hali (uzun araç çıktısı, sistem prompt'u)."""
        s = await own_session(user, session_id)
        if not 0 <= seq < len(s.events):
            raise RpcError("olay yok", "not_found", 404)
        return s.events[seq]

    async def s_request(user, session_id: str, seq: int) -> dict[str, Any]:
        """Bir model çağrısında modele giden mesajlar (İzleme → Girdi)."""
        s = await own_session(user, session_id)
        if not 0 <= seq < len(s.events) or s.events[seq]["type"] not in ("assistant/message", "error"):
            raise RpcError("model çağrısı bulunamadı", "not_found", 404)
        ev = s.events[seq]
        req = ev["data"].get("request") or {}
        upto = req.get("upto_seq", seq)
        return {"messages": s.derive_messages(upto), "tools": req.get("tools", []), "request": req}

    async def s_create(user, model: str | None = None, mode: str | None = None, profile: str | None = None) -> dict[str, Any]:
        if mode is not None and mode not in ("auto", "ask", "read-only"):
            raise ValueError("geçersiz mod")
        if profile:
            subs = _need(ctx, "subagents", "Alt ajan")
            prof = subs.get(user["id"], profile)
            if prof is None:
                raise ValueError(f"alt ajan profili yok: {profile}")
            model = model or prof.get("model") or None      # profilde model tanımlıysa sohbet onunla açılır
        agent = await ctx.agents.create(user["id"], origin="web", model=model, mode=mode, profile=profile or None)
        return agent.session.meta

    async def s_update(user, session_id: str, title: str | None = None, mode: str | None = None,
                       model: str | None = None, effort: str | None = None) -> dict[str, Any]:
        s = await own_session(user, session_id)
        fields: dict[str, Any] = {}
        if title is not None:
            fields["title"] = title[:200]
        if mode is not None:
            if mode not in ("auto", "ask", "read-only"):
                raise ValueError("geçersiz mod")
            fields["mode"] = mode
        if model is not None:
            ctx.llm.resolve(model)
            fields["model"] = model
        if effort is not None:
            if effort not in ("", "none", "minimal", "low", "medium", "high", "xhigh", "max"):
                raise ValueError("geçersiz akıl yürütme düzeyi")
            fields["effort"] = effort or None
        await ctx.sessions.update(s, **fields)
        return s.meta

    async def s_delete(user, session_id: str) -> bool:
        await own_session(user, session_id)
        await ctx.sessions.delete(session_id)
        return True

    async def s_send(user, session_id: str, content: str) -> dict[str, Any]:
        if not content.strip():
            raise ValueError("mesaj boş")
        agent = await own_agent(user, session_id)
        mid = agent.followup(content)
        return {"message_id": mid}

    async def s_cancel(user, session_id: str) -> bool:
        agent = await own_agent(user, session_id)
        await agent.cancel()
        return True

    ctx.effect(gw.expose("sessions", {
        "list": s_list, "get": s_get, "events": s_events, "event": s_event, "request": s_request,
        "create": s_create, "update": s_update, "delete": s_delete, "send": s_send, "cancel": s_cancel,
    }))

    # ------------------------------------------------------------ klasör erişimi
    def root_of(agent):
        while agent.parent is not None:
            agent = agent.parent
        return agent

    async def ac_list(user, session_id: str) -> dict[str, Any]:
        agent = root_of(await own_agent(user, session_id))
        return {"workspace": str(agent.workspace), "grants": list(agent.grants),
                "grantable_roots": settings.workspace.grantable_roots}

    async def ac_grant(user, session_id: str, path: str, write: bool = False) -> dict[str, Any]:
        agent = root_of(await own_agent(user, session_id))
        try:
            return await _need(ctx, "access", "Erişim").grant(agent, path, write, by="kullanıcı")
        except PermissionError as exc:
            raise ValueError(str(exc)) from None

    async def ac_revoke(user, session_id: str, path: str) -> bool:
        agent = root_of(await own_agent(user, session_id))
        await _need(ctx, "access", "Erişim").revoke(agent, path)
        return True

    ctx.effect(gw.expose("access", {"list": ac_list, "grant": ac_grant, "revoke": ac_revoke}))

    # ------------------------------------------------------------ approvals
    async def ap_list(user) -> list[dict[str, Any]]:
        return ctx.approval.list_for(user["id"])

    async def ap_answer(user, approval_id: str, decision: str) -> bool:
        if not ctx.approval.answer(approval_id, user["id"], decision):
            raise RpcError("onay isteği bulunamadı ya da süresi doldu", "not_found", 404)
        return True

    ctx.effect(gw.expose("approvals", {"list": ap_list, "answer": ap_answer}))

    # ------------------------------------------------------------ schedules
    def sched():
        return _need(ctx, "scheduler", "Zamanlayıcı")

    async def sc_info(user) -> dict[str, Any]:
        from harness.plugins import scheduler as sched_mod
        return {"timezone": sched_mod.tz_name()}

    async def sc_list(user) -> list[dict[str, Any]]:
        return await sched().list(user["id"])

    async def sc_create(user, name: str, prompt: str, cron: str | None = None, run_at: float | None = None,
                        mode: str = "read-only", model: str | None = None, reuse_session: bool = False,
                        paths: list[dict[str, Any]] | None = None) -> dict:
        if not name.strip() or not prompt.strip():
            raise ValueError("ad ve talimat boş olamaz")
        return await sched().create(user["id"], name=name.strip(), prompt=prompt, cron=(cron or "").strip() or None,
                                    run_at=run_at, mode=mode, model=model or None, reuse_session=reuse_session,
                                    paths=paths)

    async def sc_update(user, schedule_id: int, name: str | None = None, prompt: str | None = None,
                        cron: str | None = None, run_at: float | None = None, mode: str | None = None,
                        model: str | None = None, reuse_session: bool | None = None,
                        enabled: bool | None = None, paths: list[dict[str, Any]] | None = None) -> dict:
        fields = {k: v for k, v in dict(name=name, prompt=prompt, cron=cron, run_at=run_at, mode=mode,
                                         model=model, reuse_session=reuse_session, enabled=enabled,
                                         paths=paths).items()
                  if v is not None}
        if "cron" in fields:
            fields["cron"] = fields["cron"].strip() or None
            fields["run_at"] = None
        elif "run_at" in fields:
            fields["cron"] = None
        return await sched().update(schedule_id, user["id"], **fields)

    async def sc_delete(user, schedule_id: int) -> bool:
        await sched().delete(schedule_id, user["id"])
        return True

    async def sc_run(user, schedule_id: int) -> dict:
        return {"session_id": await sched().run_now(schedule_id, user["id"])}

    ctx.effect(gw.expose("schedules", {
        "info": sc_info, "list": sc_list, "create": sc_create, "update": sc_update,
        "delete": sc_delete, "run_now": sc_run,
    }))

    # ------------------------------------------------------------ alt ajan profilleri
    def subs():
        return _need(ctx, "subagents", "Alt ajan")

    async def sa_list(user) -> dict[str, Any]:
        return {"agents": subs().list(user["id"]),
                "tools": [t.name for t in ctx.tools.list()]}

    async def sa_save(user, name: str, description: str, instructions: str, tools: list[str] | None = None,
                      model: str | None = None, original_name: str | None = None,
                      paths: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        return await subs().save(user["id"], name=name, description=description, instructions=instructions,
                                 tools=tools, model=model or None, original_name=original_name, paths=paths)

    async def sa_delete(user, name: str) -> bool:
        await subs().delete(user["id"], name)
        return True

    ctx.effect(gw.expose("subagents", {"list": sa_list, "save": sa_save, "delete": sa_delete}))

    # ------------------------------------------------------------ users (admin)
    @remote(admin=True)
    async def u_list(user) -> list[dict[str, Any]]:
        return await auth.list_users()

    @remote(admin=True)
    async def u_create(user, username: str, password: str, role: str = "user") -> dict[str, Any]:
        return await auth.create_user(username, password, role)

    @remote(admin=True)
    async def u_update(user, user_id: int, role: str | None = None, disabled: bool | None = None,
                       password: str | None = None) -> dict[str, Any]:
        if user_id == user["id"] and (disabled or (role and role != "admin")):
            raise ValueError("kendi yönetici hesabınızı kapatamaz ya da düşüremezsiniz")
        return await auth.update_user(user_id, role=role, disabled=disabled, password=password)

    async def u_password(user, current: str, new: str) -> bool:
        row = await auth.login(user["username"], current, f"pw:{user['id']}")
        if row is None:
            raise ValueError("mevcut parola hatalı")
        await auth.update_user(user["id"], password=new)
        return True

    ctx.effect(gw.expose("users", {"list": u_list, "create": u_create, "update": u_update, "password": u_password}))

    # ------------------------------------------------------------ plugins (admin)
    @remote(admin=True)
    async def p_list(user) -> dict[str, Any]:
        pm = _need(ctx, "plugin_manager", "Eklenti yöneticisi")
        return {"plugins": pm.plugins(), "bundles": pm.bundles()}

    @remote(admin=True)
    async def p_set(user, plugin_id: str, enabled: bool) -> dict:
        return await _need(ctx, "plugin_manager", "Eklenti yöneticisi").set_plugin_enabled(plugin_id, enabled)

    @remote(admin=True)
    async def p_bundle(user, bundle: str, enabled: bool) -> dict:
        return await _need(ctx, "plugin_manager", "Eklenti yöneticisi").set_bundle_enabled(bundle, enabled)

    @remote(admin=True)
    async def p_retry(user, plugin_id: str) -> bool:
        await _need(ctx, "plugin_manager", "Eklenti yöneticisi").retry(plugin_id)
        return True

    ctx.effect(gw.expose("plugins", {"list": p_list, "set_enabled": p_set, "set_bundle": p_bundle, "retry": p_retry}))

    # ------------------------------------------------------------ canlı olaylar → WS
    def slim_one(s, ev):
        return s.slim(ev["seq"])[0] if ev["seq"] < len(s.events) else ev

    ctx.on("session/event", lambda s, ev: gw.to_user(s.owner_id, {"t": "event", "sid": s.id, "ev": slim_one(s, ev)}))
    ctx.on("agent/stream", lambda a, c: gw.to_user(a.session.owner_id, {"t": "stream", "sid": a.id, "chunk": c}))
    ctx.on("agent/status", lambda a, st: gw.to_user(a.session.owner_id, {"t": "status", "sid": a.id, "status": st}))
    def on_meta(s) -> None:
        gw.to_user(s.owner_id, {"t": "meta", "sid": s.id, "meta": s.meta})
        if not s.meta.get("parent_id"):
            gw.to_user(s.owner_id, {"t": "sessions"})

    ctx.on("session/meta", on_meta)
    ctx.on("session/created", lambda s: gw.to_user(s.owner_id, {"t": "sessions"}) if not s.meta.get("parent_id") else None)
    ctx.on("approval/request", lambda p: gw.to_user(p["owner_id"], {"t": "approval", "approval": p}))
    ctx.on("approval/resolved", lambda p: gw.to_user(p["owner_id"], {"t": "approval_resolved", "id": p["id"]}))
    ctx.on("schedule/changed", lambda owner_id: gw.to_user(owner_id, {"t": "schedules"}))
    ctx.on("subagents/changed", lambda owner_id: gw.to_user(owner_id, {"t": "subagents"}))
    ctx.on("access/changed", lambda agent: gw.to_user(agent.session.owner_id, {"t": "access", "sid": agent.id}))
    ctx.on("plugins/changed", lambda: gw.to_admins({"t": "plugins"}))

    async def deleted(sid: str) -> None:
        for c in list(gw.connections):
            c.send({"t": "sessions"})

    ctx.on("session/deleted", deleted)
