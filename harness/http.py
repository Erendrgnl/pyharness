"""Süreç ömrü boyunca yaşayan ASGI uygulaması (root servisi: ``http``).

Eklentiler rotalarını buraya ekler; eklenti durunca rotası da kalkar.
Böylece eklentiler yeniden yüklenirken HTTP sunucusu kapanmaz.
"""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.responses import PlainTextResponse
from starlette.routing import BaseRoute, Mount, Route, WebSocketRoute
from starlette.types import ASGIApp, Receive, Scope, Send


class HostCheckMiddleware:
    """DNS rebinding'e karşı Host başlığı kontrolü (trusted_hosts doluysa)."""

    def __init__(self, app: ASGIApp, allowed: list[str]) -> None:
        self.app = app
        self.allowed = {h.lower() for h in allowed}

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if self.allowed and scope["type"] in ("http", "websocket"):
            host = ""
            for k, v in scope.get("headers", []):
                if k == b"host":
                    host = v.decode("latin-1").lower()
                    break
            bare = host.rsplit(":", 1)[0] if not host.startswith("[") else host
            if host not in self.allowed and bare not in self.allowed and bare not in ("127.0.0.1", "localhost"):
                if scope["type"] == "http":
                    await PlainTextResponse("Host izinli değil", status_code=403)(scope, receive, send)
                else:
                    await send({"type": "websocket.close", "code": 4403})
                return
        await self.app(scope, receive, send)


class HttpHost:
    def __init__(self, trusted_hosts: list[str]) -> None:
        self.app = Starlette(middleware=[Middleware(HostCheckMiddleware, allowed=trusted_hosts)])

    @property
    def routes(self) -> list[BaseRoute]:
        return self.app.router.routes

    def _add(self, route: BaseRoute) -> Callable[[], None]:
        self.routes.append(route)

        def remove() -> None:
            try:
                self.routes.remove(route)
            except ValueError:
                pass

        return remove

    def route(self, path: str, endpoint: Callable[..., Any], methods: list[str] | None = None) -> Callable[[], None]:
        return self._add(Route(path, endpoint, methods=methods))

    def websocket(self, path: str, endpoint: Callable[..., Any]) -> Callable[[], None]:
        return self._add(WebSocketRoute(path, endpoint))

    def mount(self, path: str, app: ASGIApp, name: str | None = None) -> Callable[[], None]:
        return self._add(Mount(path, app=app, name=name))
