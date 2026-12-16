"""MCP istemcisi: yapılandırma modeli, stdio / streamable HTTP taşıma ve yardımcılar.

Eklenti değildir; ``harness.plugins.mcp`` bunu kullanır. Dış bağımlılığı yoktur
(httpx ve pydantic zaten gerekli paketler).
"""
from __future__ import annotations

from collections.abc import Callable

import asyncio
import contextlib
import fnmatch
import hashlib
import itertools
import json
import logging
import re
from typing import Any, Literal

import httpx
from pydantic import BaseModel, Field, model_validator

from harness.compat import IS_WINDOWS, kill_tree, resolve_command

log = logging.getLogger("harness.mcp")

PROTOCOL_VERSION = "2025-06-18"
SERVER_ID_RX = re.compile(r"^[a-z0-9][a-z0-9_-]{0,30}$")
ENV_KEY_RX = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
HEADER_KEY_RX = re.compile(r"^[A-Za-z0-9-]{1,64}$")
TOOL_NAME_RX = re.compile(r"[^a-zA-Z0-9_-]")
MAX_TOOL_NAME = 64
MAX_INSTRUCTIONS = 1000
STDIO_LINE_LIMIT = 16 * 1024 * 1024


# ---------------------------------------------------------------- yapılandırma
class PathEntry(BaseModel):
    """stdio sunucusunun erişebileceği klasör (altları dahil)."""
    path: str
    write: bool = False


class ServerConfig(BaseModel):
    """Bir kullanıcının MCP sunucu tanımı (kullanıcının kendi dosyasında saklanır)."""
    id: str
    description: str = ""
    transport: Literal["stdio", "http"] = "stdio"
    enabled: bool = True
    # stdio (kullanıcının çalışma dizininde çalışır)
    command: str | None = None
    args: list[str] = Field(default_factory=list)
    env: dict[str, str] = Field(default_factory=dict)
    # stdio sandbox: süreç yalnızca kullanıcının çalışma dizinini ve burada tanımlı klasörleri görür (sandbox açıksa)
    paths: list[PathEntry] = Field(default_factory=list)
    allow_network: bool = True       # çoğu MCP sunucusu uzak API'lere bağlanır; yönetici politikası (stdio_allow_network) sınırlar
    # http
    url: str | None = None
    headers: dict[str, str] = Field(default_factory=dict)
    # araç süzme ve onay (fnmatch kalıpları, MCP'deki özgün araç adına uygulanır)
    tools_allow: list[str] = Field(default_factory=list)
    tools_deny: list[str] = Field(default_factory=list)
    read_only_tools: list[str] = Field(default_factory=list)
    trust_read_only_hint: bool = True
    # süreler (saniye)
    startup_timeout: float = Field(30.0, gt=0, le=300)
    call_timeout: float = Field(120.0, gt=0, le=1800)

    @model_validator(mode="after")
    def _check(self) -> "ServerConfig":
        if not SERVER_ID_RX.match(self.id):
            raise ValueError(f"geçersiz sunucu id'si: {self.id!r} (küçük harf, rakam, _ ve -)")
        if self.transport == "stdio" and not (self.command or "").strip():
            raise ValueError("stdio için command zorunlu")
        if self.transport == "http" and not (self.url or "").strip():
            raise ValueError("http için url zorunlu")
        for k in self.env:
            if not ENV_KEY_RX.match(k):
                raise ValueError(f"geçersiz ortam değişkeni adı: {k!r}")
        for k, v in self.headers.items():
            if not HEADER_KEY_RX.match(k) or "\n" in v or "\r" in v:
                raise ValueError(f"geçersiz başlık: {k!r}")
        return self


# ------------------------------------------------------------------ istemci
class McpError(Exception):
    def __init__(self, message: str, code: int | None = None) -> None:
        super().__init__(message)
        self.code = code


class McpAuthRequired(McpError):
    """Sunucu 401 döndü ve (varsa) yenilenebilir bir OAuth belirteci de işe yaramadı: kullanıcı giriş yapmalı."""
    def __init__(self, message: str, www_authenticate: str = "") -> None:
        super().__init__(message, 401)
        self.www_authenticate = www_authenticate


class _Unauthorized(Exception):
    def __init__(self, www_authenticate: str) -> None:
        super().__init__("401")
        self.www_authenticate = www_authenticate


def _rpc_error(err: dict[str, Any]) -> McpError:
    return McpError(str(err.get("message", "bilinmeyen hata")), err.get("code"))


class Client:
    """JSON-RPC istemcisinin ortak kısmı. Alt sınıflar taşıma katmanını sağlar."""

    def __init__(self, cfg: ServerConfig) -> None:
        self.cfg = cfg
        self.closed = asyncio.Event()
        self.on_notification: Any = None  # async (method, params) -> None
        self.server_info: dict[str, Any] = {}
        self.instructions: str = ""
        self._ids = itertools.count(1)

    # --- alt sınıflar
    async def start(self) -> None: ...
    async def request(self, method: str, params: dict[str, Any] | None, timeout: float) -> Any: ...
    async def notify(self, method: str, params: dict[str, Any] | None = None) -> None: ...
    async def close(self) -> None: ...

    # --- MCP işlemleri
    async def initialize(self, timeout: float) -> None:
        res = await self.request("initialize", {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {},
            "clientInfo": {"name": "pyharness", "version": "0.3"},
        }, timeout)
        self.server_info = res.get("serverInfo") or {}
        self.instructions = str(res.get("instructions") or "")[:MAX_INSTRUCTIONS]
        self._negotiated(res.get("protocolVersion"))
        await self.notify("notifications/initialized")

    def _negotiated(self, version: Any) -> None:
        pass

    async def list_tools(self, timeout: float) -> list[dict[str, Any]]:
        tools: list[dict[str, Any]] = []
        cursor = None
        for _ in range(50):  # sayfalama sınırı
            res = await self.request("tools/list", {"cursor": cursor} if cursor else {}, timeout)
            tools.extend(res.get("tools") or [])
            cursor = res.get("nextCursor")
            if not cursor:
                break
        return tools

    async def call_tool(self, tool_name: str, arguments: dict[str, Any], timeout: float) -> dict[str, Any]:
        return await self.request("tools/call", {"name": tool_name, "arguments": arguments}, timeout)


class StdioClient(Client):
    def __init__(self, cfg: ServerConfig, env: dict[str, str], cwd: str | None = None,
                 wrap: "Callable[[list[str]], list[str]] | None" = None) -> None:
        super().__init__(cfg)
        self._env = env
        self._cwd = cwd
        self._wrap = wrap                 # sandbox: komut satırını sarar (None = kısıtsız)
        self._proc: asyncio.subprocess.Process | None = None
        self._pending: dict[int, asyncio.Future] = {}
        self._tasks: list[asyncio.Task] = []

    async def start(self) -> None:
        argv = [resolve_command(self.cfg.command), *self.cfg.args]
        if self._wrap is not None:
            argv = self._wrap(argv)
        self._proc = await asyncio.create_subprocess_exec(
            *argv,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            env=self._env, cwd=self._cwd, limit=STDIO_LINE_LIMIT,
        )
        self._tasks = [asyncio.create_task(self._read_loop()), asyncio.create_task(self._stderr_loop())]

    async def _stderr_loop(self) -> None:
        assert self._proc and self._proc.stderr
        async for line in self._proc.stderr:
            log.debug("[%s stderr] %s", self.cfg.id, line.decode("utf-8", "replace").rstrip())

    async def _read_loop(self) -> None:
        assert self._proc and self._proc.stdout
        try:
            async for line in self._proc.stdout:
                line = line.strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except json.JSONDecodeError:
                    log.debug("[%s] JSON olmayan stdout satırı atlandı", self.cfg.id)
                    continue
                if isinstance(msg, dict):
                    await self._dispatch(msg)
        except (asyncio.LimitOverrunError, ValueError) as exc:
            log.warning("[%s] okuma hatası: %r", self.cfg.id, exc)
        finally:
            self._fail_pending(McpError("MCP süreci kapandı"))
            self.closed.set()

    async def _dispatch(self, msg: dict[str, Any]) -> None:
        mid, method = msg.get("id"), msg.get("method")
        if method is None:  # yanıt
            fut = self._pending.pop(mid, None) if isinstance(mid, int) else None
            if fut and not fut.done():
                if "error" in msg:
                    fut.set_exception(_rpc_error(msg["error"]))
                else:
                    fut.set_result(msg.get("result") or {})
        elif mid is not None:  # sunucudan istek
            if method == "ping":
                await self._send({"jsonrpc": "2.0", "id": mid, "result": {}})
            else:
                await self._send({"jsonrpc": "2.0", "id": mid,
                                  "error": {"code": -32601, "message": f"desteklenmeyen yöntem: {method}"}})
        elif self.on_notification:
            await self.on_notification(method, msg.get("params") or {})

    def _fail_pending(self, exc: Exception) -> None:
        for fut in self._pending.values():
            if not fut.done():
                fut.set_exception(exc)
        self._pending.clear()

    async def _send(self, msg: dict[str, Any]) -> None:
        if self._proc is None or self._proc.stdin is None or self.closed.is_set():
            raise McpError("MCP bağlantısı kapalı")
        try:
            self._proc.stdin.write((json.dumps(msg, ensure_ascii=False) + "\n").encode())
            await self._proc.stdin.drain()
        except (BrokenPipeError, ConnectionResetError) as exc:
            raise McpError("MCP bağlantısı kapalı") from exc

    async def request(self, method: str, params: dict[str, Any] | None, timeout: float) -> Any:
        rid = next(self._ids)
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        self._pending[rid] = fut
        try:
            await self._send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params or {}})
            return await asyncio.wait_for(fut, timeout)
        except asyncio.TimeoutError:
            with contextlib.suppress(McpError):
                await self.notify("notifications/cancelled", {"requestId": rid, "reason": "zaman aşımı"})
            raise McpError(f"{method}: {timeout:g} sn içinde yanıt gelmedi") from None
        finally:
            self._pending.pop(rid, None)

    async def notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        msg: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params:
            msg["params"] = params
        await self._send(msg)

    async def close(self) -> None:
        proc = self._proc
        if proc is not None and proc.returncode is None:
            with contextlib.suppress(Exception):
                if proc.stdin:
                    proc.stdin.close()
            try:
                await asyncio.wait_for(proc.wait(), 3)
            except asyncio.TimeoutError:
                if IS_WINDOWS:
                    kill_tree(proc)        # npx.cmd → node: terminate yalnızca kabuğu kapatır
                with contextlib.suppress(ProcessLookupError):
                    proc.terminate()
                try:
                    await asyncio.wait_for(proc.wait(), 3)
                except asyncio.TimeoutError:
                    with contextlib.suppress(ProcessLookupError):
                        proc.kill()
                    await proc.wait()
        for t in self._tasks:
            t.cancel()
        for t in self._tasks:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await t
        self._fail_pending(McpError("MCP bağlantısı kapatıldı"))
        self.closed.set()


class HttpClient(Client):
    """Streamable HTTP: her istek bir POST; yanıt JSON ya da SSE olabilir.

    Sunucudan gelen kalıcı akış (GET) açılmaz; bu yüzden ``list_changed``
    bildirimleri alınmaz, araç listesi yeniden bağlanınca tazelenir.
    """

    def __init__(self, cfg: ServerConfig, headers: dict[str, str], transport: httpx.AsyncBaseTransport | None,
                 auth: Any = None) -> None:
        super().__init__(cfg)
        # auth: OAuth oturumu (async token() -> str | None, async refresh() -> bool). Kullanıcı kendi Authorization
        # başlığını tanımladıysa o kazanır ve OAuth devreye girmez.
        self._auth = None if any(k.lower() == "authorization" for k in headers) else auth
        base = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json", **headers}
        self._http = httpx.AsyncClient(headers=base, timeout=httpx.Timeout(None, connect=15.0),
                                       transport=transport, trust_env=False)
        self._session_id: str | None = None

    async def start(self) -> None:
        pass

    def _negotiated(self, version: Any) -> None:
        self._http.headers["MCP-Protocol-Version"] = str(version or PROTOCOL_VERSION)

    def _headers(self) -> dict[str, str]:
        return {"Mcp-Session-Id": self._session_id} if self._session_id else {}

    async def _post(self, body: dict[str, Any], want_id: int | None) -> Any:
        refreshed = False
        while True:
            try:
                return await self._post_once(body, want_id)
            except _Unauthorized as exc:
                if self._auth is not None and not refreshed and await self._auth.refresh():
                    refreshed = True
                    continue
                self.closed.set()  # oturum ortasında yetki düştüyse yeniden bağlanılır (ve giriş istenir)
                raise McpAuthRequired("giriş gerekli (OAuth)", exc.www_authenticate) from None

    async def _post_once(self, body: dict[str, Any], want_id: int | None) -> Any:
        headers = self._headers()
        token = await self._auth.token() if self._auth is not None else None
        if token:
            headers["Authorization"] = f"Bearer {token}"
        async with self._http.stream("POST", self.cfg.url, json=body, headers=headers) as resp:
            if resp.status_code == 401:
                await resp.aread()
                raise _Unauthorized(resp.headers.get("www-authenticate", ""))
            if resp.status_code == 404 and self._session_id:
                self.closed.set()  # oturum süresi doldu: yeniden bağlanılacak
                raise McpError("MCP oturumu sona erdi")
            if resp.status_code >= 400:
                text = (await resp.aread()).decode("utf-8", "replace")[:500]
                raise McpError(f"HTTP {resp.status_code}: {text}")
            sid = resp.headers.get("mcp-session-id")
            if sid:
                self._session_id = sid
            if want_id is None:
                await resp.aread()
                return None
            ctype = resp.headers.get("content-type", "")
            if ctype.startswith("text/event-stream"):
                async for msg in _sse_messages(resp):
                    if msg.get("method") is not None:
                        if msg.get("id") is None and self.on_notification:
                            await self.on_notification(msg["method"], msg.get("params") or {})
                        continue
                    if msg.get("id") == want_id:
                        return _unwrap(msg)
                raise McpError("SSE akışı yanıt olmadan bitti")
            msg = json.loads(await resp.aread())
            if isinstance(msg, list):
                msg = next((m for m in msg if m.get("id") == want_id), {})
            return _unwrap(msg)

    async def request(self, method: str, params: dict[str, Any] | None, timeout: float) -> Any:
        rid = next(self._ids)
        body = {"jsonrpc": "2.0", "id": rid, "method": method, "params": params or {}}
        try:
            return await asyncio.wait_for(self._post(body, rid), timeout)
        except asyncio.TimeoutError:
            raise McpError(f"{method}: {timeout:g} sn içinde yanıt gelmedi") from None
        except httpx.HTTPError as exc:
            raise McpError(f"{type(exc).__name__}: {exc}") from exc

    async def notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        body: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params:
            body["params"] = params
        try:
            await self._post(body, None)
        except httpx.HTTPError as exc:
            raise McpError(f"{type(exc).__name__}: {exc}") from exc

    async def close(self) -> None:
        if self._session_id:
            with contextlib.suppress(Exception):
                await self._http.delete(self.cfg.url, headers=self._headers())
        await self._http.aclose()
        self.closed.set()


def _unwrap(msg: dict[str, Any]) -> Any:
    if "error" in msg:
        raise _rpc_error(msg["error"])
    return msg.get("result") or {}


async def _sse_messages(resp: httpx.Response):
    data: list[str] = []
    async for line in resp.aiter_lines():
        if line == "":
            if data:
                with contextlib.suppress(json.JSONDecodeError):
                    msg = json.loads("\n".join(data))
                    if isinstance(msg, dict):
                        yield msg
                data = []
        elif line.startswith("data:"):
            data.append(line[5:].lstrip(" "))


# ------------------------------------------------------------------- yardımcılar
def local_name(owner: int, server_id: str, tool_name: str) -> str:
    """Kayıt defterinde benzersiz araç adı: ``mcp<kullanıcı>__<sunucu>__<araç>`` (en çok 64 karakter)."""
    base = f"mcp{owner}__{server_id}__{TOOL_NAME_RX.sub('_', tool_name)}"
    if len(base) <= MAX_TOOL_NAME:
        return base
    digest = hashlib.sha1(f"{owner}/{server_id}/{tool_name}".encode()).hexdigest()[:8]
    return f"{base[:MAX_TOOL_NAME - 9]}_{digest}"


def clean_schema(schema: Any) -> dict[str, Any]:
    s = dict(schema) if isinstance(schema, dict) else {}
    s.pop("$schema", None)
    s["type"] = "object"
    if not isinstance(s.get("properties"), dict):
        s["properties"] = {}
    return s


def render_result(res: dict[str, Any]) -> str:
    parts: list[str] = []
    for block in res.get("content") or []:
        kind = block.get("type")
        if kind == "text":
            parts.append(str(block.get("text", "")))
        elif kind in ("image", "audio"):
            size = len(block.get("data") or "")
            parts.append(f"[{kind}: {block.get('mimeType', '?')}, ~{size * 3 // 4} bayt; metne çevrilemedi]")
        elif kind == "resource":
            r = block.get("resource") or {}
            parts.append(str(r["text"]) if "text" in r else f"[kaynak: {r.get('uri', '?')} ({r.get('mimeType', '?')})]")
        elif kind == "resource_link":
            parts.append(f"[bağlantı: {block.get('uri', '?')}]")
        else:
            parts.append(json.dumps(block, ensure_ascii=False))
    text = "\n".join(p for p in parts if p)
    if not text and res.get("structuredContent") is not None:
        text = json.dumps(res["structuredContent"], ensure_ascii=False, indent=2)
    return text


def match(patterns: list[str], value: str) -> bool:
    return any(fnmatch.fnmatchcase(value, p) for p in patterns)
