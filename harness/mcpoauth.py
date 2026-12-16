"""MCP sunucuları için OAuth 2.1 istemcisi: yetkilendirme kodu + PKCE, dinamik istemci kaydı, belirteç yenileme.

Eklenti değildir; ``harness.plugins.mcp`` kullanır. Akış (MCP yetkilendirme belirtimi):

1. Sunucu 401 döner (``WWW-Authenticate: Bearer resource_metadata="..."``).
2. Korunan kaynak üstverisi (RFC 9728) → yetkilendirme sunucusu üstverisi (RFC 8414 / OIDC) bulunur.
3. İstemci dinamik olarak kaydedilir (RFC 7591); herkese açık istemci, ``token_endpoint_auth_method: none``.
4. Kullanıcı tarayıcıda onaylar; ``/oauth/mcp/callback`` kodu alır; PKCE (S256) ile belirtece çevrilir.
5. Belirteç süresi dolunca ``refresh_token`` ile yenilenir.

Belirteçler kullanıcının ``mcp_users`` dosyasında (0600) durur; ajan araçları bu dizini okuyamaz.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import re
import secrets
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import urlencode, urlparse

import httpx

from harness.mcpclient import PROTOCOL_VERSION, McpError

CALLBACK_PATH = "/oauth/mcp/callback"
CLIENT_NAME = "PyHarness"
PENDING_TTL = 600.0          # kullanıcının onay vermesi için süre (sn)
EXPIRY_SKEW = 30.0           # süresi dolmadan bu kadar önce yenile
HTTP_TIMEOUT = 20.0
LOOPBACK = ("localhost", "127.0.0.1", "::1")


class McpOAuthError(McpError):
    pass


def new_http(transport: httpx.AsyncBaseTransport | None = None) -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=HTTP_TIMEOUT, transport=transport, trust_env=False, follow_redirects=False)


def check_url(url: str, what: str) -> str:
    """Sunucudan gelen adreslere yalnızca https (yerel geliştirmede http) ile gidilir."""
    u = urlparse(url or "")
    if u.scheme not in ("http", "https") or not u.hostname:
        raise McpOAuthError(f"{what}: geçersiz adres")
    if u.scheme == "http" and u.hostname not in LOOPBACK:
        raise McpOAuthError(f"{what}: https gerekli ({u.hostname})")
    return url


def parse_www_authenticate(header: str) -> dict[str, str]:
    return {k.lower(): v for k, v in re.findall(r'(\w+)="([^"]*)"', header or "")}


def _well_known(url: str, suffix: str) -> str:
    u = urlparse(url)
    return f"{u.scheme}://{u.netloc}/.well-known/{suffix}{u.path.rstrip('/')}"


def _origin(url: str) -> str:
    u = urlparse(url)
    return f"{u.scheme}://{u.netloc}"


async def _get_json(http: httpx.AsyncClient, url: str) -> dict[str, Any] | None:
    try:
        r = await http.get(check_url(url, "üstveri"), headers={"Accept": "application/json"})
        if r.status_code == 200:
            data = r.json()
            return data if isinstance(data, dict) else None
    except (httpx.HTTPError, ValueError, McpOAuthError):
        pass
    return None


async def probe(http: httpx.AsyncClient, url: str, headers: dict[str, str]) -> str:
    """Sunucuya kimliksiz bir ``initialize`` yollar; 401 ise ``WWW-Authenticate`` başlığını döndürür."""
    body = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
        "protocolVersion": PROTOCOL_VERSION, "capabilities": {}, "clientInfo": {"name": "pyharness", "version": "0.3"}}}
    base = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
    base.update({k: v for k, v in headers.items() if k.lower() != "authorization"})
    try:
        r = await http.post(url, json=body, headers=base)
    except httpx.HTTPError as exc:
        raise McpOAuthError(f"sunucuya ulaşılamadı: {type(exc).__name__}: {exc}") from exc
    return r.headers.get("www-authenticate", "") if r.status_code == 401 else ""


async def discover(http: httpx.AsyncClient, server_url: str, www_authenticate: str = "") -> dict[str, Any]:
    """Yetkilendirme uç noktalarını bulur: ``{issuer, authorization_endpoint, token_endpoint,
    registration_endpoint, scope}``."""
    params = parse_www_authenticate(www_authenticate)
    candidates = [c for c in (params.get("resource_metadata"), _well_known(server_url, "oauth-protected-resource"),
                              f"{_origin(server_url)}/.well-known/oauth-protected-resource") if c]
    prm: dict[str, Any] | None = None
    for c in candidates:
        prm = await _get_json(http, c)
        if prm:
            break
    servers = (prm or {}).get("authorization_servers")
    issuer = servers[0] if isinstance(servers, list) and servers and isinstance(servers[0], str) else _origin(server_url)
    check_url(issuer, "yetkilendirme sunucusu")
    meta: dict[str, Any] | None = None
    for c in (_well_known(issuer, "oauth-authorization-server"), _well_known(issuer, "openid-configuration"),
              f"{issuer.rstrip('/')}/.well-known/openid-configuration"):
        meta = await _get_json(http, c)
        if meta:
            break
    if meta is None:   # 2025-03-26 belirtimindeki varsayılan uç noktalar
        base = _origin(issuer)
        meta = {"authorization_endpoint": f"{base}/authorize", "token_endpoint": f"{base}/token",
                "registration_endpoint": f"{base}/register"}
    methods = meta.get("code_challenge_methods_supported")
    if isinstance(methods, list) and "S256" not in methods:
        raise McpOAuthError("yetkilendirme sunucusu PKCE (S256) desteklemiyor")
    for key in ("authorization_endpoint", "token_endpoint"):
        if not isinstance(meta.get(key), str):
            raise McpOAuthError(f"yetkilendirme üstverisinde {key} yok")
        check_url(meta[key], key)
    scopes = (prm or {}).get("scopes_supported")
    scope = params.get("scope") or (" ".join(scopes) if isinstance(scopes, list) and scopes else "")
    return {"issuer": issuer, "authorization_endpoint": meta["authorization_endpoint"],
            "token_endpoint": meta["token_endpoint"], "registration_endpoint": meta.get("registration_endpoint") or "",
            "scope": scope}


async def register_client(http: httpx.AsyncClient, meta: dict[str, Any], redirect_uri: str) -> dict[str, Any]:
    ep = meta.get("registration_endpoint")
    if not ep:
        raise McpOAuthError("sunucu dinamik istemci kaydını desteklemiyor (registration_endpoint yok)")
    body = {"client_name": CLIENT_NAME, "redirect_uris": [redirect_uri], "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"], "token_endpoint_auth_method": "none"}
    try:
        r = await http.post(check_url(ep, "kayıt adresi"), json=body, headers={"Accept": "application/json"})
        data = r.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise McpOAuthError(f"istemci kaydı başarısız: {type(exc).__name__}: {exc}") from exc
    if r.status_code not in (200, 201) or not isinstance(data, dict) or not data.get("client_id"):
        detail = data.get("error_description") or data.get("error") if isinstance(data, dict) else ""
        raise McpOAuthError(f"istemci kaydı reddedildi (HTTP {r.status_code}) {detail or ''}".strip())
    out = {"client_id": str(data["client_id"])}
    if data.get("client_secret"):
        out["client_secret"] = str(data["client_secret"])
    return out


def new_pkce() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


def authorize_url(rec: dict[str, Any], challenge: str, state: str) -> str:
    q = {"response_type": "code", "client_id": rec["client_id"], "redirect_uri": rec["redirect_uri"],
         "code_challenge": challenge, "code_challenge_method": "S256", "state": state, "resource": rec["resource"]}
    if rec.get("scope"):
        q["scope"] = rec["scope"]
    sep = "&" if "?" in rec["authorization_endpoint"] else "?"
    return rec["authorization_endpoint"] + sep + urlencode(q)


async def _token_request(http: httpx.AsyncClient, rec: dict[str, Any], form: dict[str, str]) -> dict[str, Any]:
    form = {**form, "client_id": rec["client_id"], "resource": rec["resource"]}
    if rec.get("client_secret"):
        form["client_secret"] = rec["client_secret"]
    try:
        r = await http.post(check_url(rec["token_endpoint"], "token adresi"), data=form, headers={"Accept": "application/json"})
        data = r.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise McpOAuthError(f"token isteği başarısız: {type(exc).__name__}: {exc}") from exc
    if r.status_code != 200 or not isinstance(data, dict) or not data.get("access_token"):
        detail = (data.get("error_description") or data.get("error")) if isinstance(data, dict) else ""
        err = McpOAuthError(f"token reddedildi (HTTP {r.status_code}) {detail or ''}".strip())
        err.code = r.status_code
        raise err
    return data


def _tokens(data: dict[str, Any], old: dict[str, Any] | None = None) -> dict[str, Any]:
    ttl = data.get("expires_in")
    return {"access_token": str(data["access_token"]),
            "refresh_token": str(data.get("refresh_token") or (old or {}).get("refresh_token") or ""),   # dönmezse eskisi geçerli
            "expires_at": time.time() + float(ttl) if isinstance(ttl, (int, float)) and ttl > 0 else None}


async def exchange_code(http: httpx.AsyncClient, rec: dict[str, Any], code: str, verifier: str) -> dict[str, Any]:
    data = await _token_request(http, rec, {"grant_type": "authorization_code", "code": code,
                                            "redirect_uri": rec["redirect_uri"], "code_verifier": verifier})
    return _tokens(data)


class Pending:
    """Kullanıcı tarayıcıda onay verene kadar bellekte tutulan yetkilendirme isteği (tek kullanımlık)."""

    def __init__(self, uid: int, sid: str, verifier: str, rec: dict[str, Any]) -> None:
        self.uid, self.sid, self.verifier, self.rec = uid, sid, verifier, rec
        self.created = time.time()

    @property
    def expired(self) -> bool:
        return time.time() - self.created > PENDING_TTL


class OAuthSession:
    """``HttpClient``'ın ``auth`` arayüzü: geçerli belirteci verir, gerektiğinde yeniler ve kalıcılaştırır."""

    def __init__(self, get: Callable[[], dict[str, Any] | None], put: Callable[[dict[str, Any] | None], None],
                 transport: httpx.AsyncBaseTransport | None) -> None:
        self._get, self._put, self._transport = get, put, transport
        self._lock = asyncio.Lock()

    async def token(self) -> str | None:
        rec = self._get()
        tok = (rec or {}).get("tokens")
        if not tok:
            return None
        exp = tok.get("expires_at")
        if exp and exp - EXPIRY_SKEW < time.time() and tok.get("refresh_token"):
            await self.refresh(only_if_stale=True)
            tok = ((self._get() or {}).get("tokens")) or {}
        return tok.get("access_token") or None

    async def refresh(self, only_if_stale: bool = False) -> bool:
        async with self._lock:
            rec = self._get()
            tok = (rec or {}).get("tokens") or {}
            if not rec or not tok.get("refresh_token"):
                return False
            exp = tok.get("expires_at")
            if only_if_stale and not (exp and exp - EXPIRY_SKEW < time.time()):
                return True      # beklerken başka bir istek yeniledi
            try:
                async with new_http(self._transport) as http:
                    data = await _token_request(http, rec, {"grant_type": "refresh_token", "refresh_token": tok["refresh_token"]})
            except McpOAuthError as exc:
                if exc.code in (400, 401):      # refresh_token geçersiz: yeniden giriş gerekir
                    self._put({k: v for k, v in rec.items() if k != "tokens"})
                return False
            self._put({**rec, "tokens": _tokens(data, tok)})
            return True
