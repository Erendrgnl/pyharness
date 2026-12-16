"""Tarayıcı ↔ sunucu iletişimi (ctx.gateway).

RPC  : ``POST /api/rpc/{namespace}/{method}``  gövde: ``{"args": {...}}``
       Eklentiler metotlarını ``ctx.gateway.expose(ns, {...})`` ile açar; argümanlar
       fonksiyon imzasından üretilen Pydantic modeliyle doğrulanır. İlk parametre
       her zaman oturum açmış kullanıcıdır (``user``).
WS   : ``/ws``  sunucudan kullanıcıya canlı olaylar (oturum olayları, model akışı,
       onay istekleri, terminal çıktısı); tarayıcıdan terminal girdisi.

Güvenlik: çerez SameSite=Strict, durum değiştiren isteklerde ``X-Harness: 1``
başlığı zorunlu (CSRF), WS bağlantısında Origin == Host kontrolü.
"""
from __future__ import annotations

import asyncio
import inspect
import json
import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, ValidationError, create_model
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.websockets import WebSocket, WebSocketDisconnect

from harness.plugins.auth import COOKIE

name = "gateway"
inject = ("auth", "http")
log = logging.getLogger("harness.gateway")


class RpcError(Exception):
    def __init__(self, message: str, code: str = "bad_request", status: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.status = status


@dataclass
class RemoteMethod:
    fn: Callable[..., Any]
    model: type[BaseModel]
    admin: bool


def remote(admin: bool = False):
    def deco(fn):
        fn.__remote_admin__ = admin
        return fn
    return deco


def _build_model(fn: Callable[..., Any]) -> type[BaseModel]:
    sig = inspect.signature(fn)
    fields: dict[str, Any] = {}
    hints = getattr(fn, "__annotations__", {})
    for i, (pname, param) in enumerate(sig.parameters.items()):
        if i == 0:  # user
            continue
        ann = hints.get(pname, Any)
        if isinstance(ann, str):
            ann = eval(ann, fn.__globals__)  # noqa: S307 - kendi kodumuzdaki tip ipuçları
        default = ... if param.default is inspect.Parameter.empty else param.default
        fields[pname] = (ann, default)
    return create_model(f"{fn.__name__}_args", __config__=ConfigDict(extra="forbid"), **fields)


def same_origin(origin: str | None, host: str | None) -> bool:
    if not origin:
        return True  # tarayıcı dışı istemci
    return urlparse(origin).netloc.lower() == (host or "").lower()


class Connection:
    def __init__(self, ws: WebSocket, user: dict[str, Any]) -> None:
        self.ws = ws
        self.user = user
        self.queue: asyncio.Queue = asyncio.Queue(maxsize=2000)

    def send(self, msg: dict[str, Any]) -> None:
        try:
            self.queue.put_nowait(msg)
        except asyncio.QueueFull:
            log.warning("WS kuyruğu doldu, bağlantı kapatılıyor (%s)", self.user["username"])
            asyncio.create_task(self.ws.close(code=4008))


class Gateway:
    def __init__(self, ctx) -> None:
        self.ctx = ctx
        self.namespaces: dict[str, dict[str, RemoteMethod]] = {}
        self.connections: set[Connection] = set()
        self.ws_handlers: dict[str, Callable[..., Any]] = {}

    # ------------------------------------------------------------- RPC
    def expose(self, namespace: str, methods: dict[str, Callable[..., Any]]) -> Callable[[], None]:
        ns = self.namespaces.setdefault(namespace, {})
        for mname, fn in methods.items():
            ns[mname] = RemoteMethod(fn, _build_model(fn), getattr(fn, "__remote_admin__", False))

        def dispose() -> None:
            for mname in methods:
                ns.pop(mname, None)
            if not ns:
                self.namespaces.pop(namespace, None)

        return dispose

    async def current_user(self, request: Request) -> dict[str, Any] | None:
        return await self.ctx.auth.user_from_cookie(request.cookies.get(COOKIE))

    async def handle_rpc(self, request: Request) -> JSONResponse:
        ns, mname = request.path_params["ns"], request.path_params["method"]
        try:
            user = await self.current_user(request)
            if user is None:
                raise RpcError("oturum açılmamış", "unauthorized", 401)
            if request.headers.get("x-harness") != "1":
                raise RpcError("CSRF başlığı eksik", "forbidden", 403)
            method = self.namespaces.get(ns, {}).get(mname)
            if method is None:
                raise RpcError(f"bilinmeyen metot: {ns}.{mname} (eklentisi kapalı olabilir)", "not_found", 404)
            if method.admin and user["role"] != "admin":
                raise RpcError("bu işlem için yönetici yetkisi gerekir", "forbidden", 403)
            try:
                body = await request.json() if await request.body() else {}
            except json.JSONDecodeError:
                raise RpcError("geçersiz JSON") from None
            try:
                args = method.model.model_validate(body.get("args") or {})
            except ValidationError as exc:
                raise RpcError(f"geçersiz argüman: {exc.errors(include_url=False)}") from None
            result = method.fn(user, **dict(args))
            if inspect.isawaitable(result):
                result = await result
            return JSONResponse({"ok": True, "result": result})
        except RpcError as exc:
            return JSONResponse({"ok": False, "error": {"code": exc.code, "message": str(exc)}}, status_code=exc.status)
        except (ValueError, KeyError) as exc:
            msg = exc.args[0] if exc.args else str(exc)
            return JSONResponse({"ok": False, "error": {"code": "bad_request", "message": str(msg)}}, status_code=400)
        except PermissionError as exc:
            return JSONResponse({"ok": False, "error": {"code": "forbidden", "message": str(exc)}}, status_code=403)
        except Exception as exc:
            log.exception("RPC hatası %s.%s", ns, mname)
            return JSONResponse({"ok": False, "error": {"code": "internal", "message": f"{type(exc).__name__}: {exc}"}}, status_code=500)

    # ------------------------------------------------------------- WS
    def to_user(self, user_id: int, msg: dict[str, Any]) -> None:
        for c in list(self.connections):
            if c.user["id"] == user_id:
                c.send(msg)

    def to_admins(self, msg: dict[str, Any]) -> None:
        for c in list(self.connections):
            if c.user["role"] == "admin":
                c.send(msg)

    def on_ws(self, msg_type: str, handler: Callable[..., Any]) -> Callable[[], None]:
        self.ws_handlers[msg_type] = handler
        return lambda: self.ws_handlers.pop(msg_type, None)

    async def handle_ws(self, ws: WebSocket) -> None:
        if not same_origin(ws.headers.get("origin"), ws.headers.get("host")):
            await ws.close(code=4403)
            return
        user = await self.ctx.auth.user_from_cookie(ws.cookies.get(COOKIE))
        if user is None:
            await ws.close(code=4401)
            return
        await ws.accept()
        conn = Connection(ws, user)
        self.connections.add(conn)
        conn.send({"t": "ready", "user": user})

        async def sender() -> None:
            while True:
                msg = await conn.queue.get()
                await ws.send_text(json.dumps(msg, ensure_ascii=False, default=str))

        send_task = asyncio.create_task(sender())
        try:
            while True:
                raw = await ws.receive_text()
                try:
                    msg = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                if msg.get("t") == "ping":
                    conn.send({"t": "pong"})
                    continue
                handler = self.ws_handlers.get(msg.get("t", ""))
                if handler is not None:
                    try:
                        r = handler(conn, msg)
                        if inspect.isawaitable(r):
                            await r
                    except Exception as exc:
                        conn.send({"t": "error", "message": str(exc)})
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            send_task.cancel()
            self.connections.discard(conn)

    async def close_all(self) -> None:
        for c in list(self.connections):
            try:
                await c.ws.close(code=1012)
            except Exception:
                pass
        self.connections.clear()


async def apply(ctx, config) -> None:
    gw = Gateway(ctx)
    ctx.effect(ctx.http.route("/api/rpc/{ns}/{method}", gw.handle_rpc, methods=["POST"]))
    ctx.effect(ctx.http.websocket("/ws", gw.handle_ws))
    ctx.effect(gw.close_all)
    await ctx.provide("gateway", gw)
