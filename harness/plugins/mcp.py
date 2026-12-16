"""Kullanıcıya özel MCP sunucuları (ctx.mcp).

Her kullanıcı kendi MCP sunucularını (stdio ya da streamable HTTP) kendi token'larıyla
tanımlar. Tanımlar harness veri dizininde, çalışma dizinlerinin dışında, kullanıcı başına
bir dosyada tutulur (``<data>/mcp_users/<kullanıcı_id>.json``, izin 0600): ajan araçları
bu dosyayı okuyamaz ya da değiştiremez. Ortak (yönetici) sunucu yoktur.

Erişim varsayılan olarak kapalıdır; bir sunucunun araçları ajana yalnızca şu koşullarla görünür:

1. sunucu sahibine aittir ve tanımda açıktır (``enabled``),
2. oturumda açılmıştır (sohbet başlığındaki "MCP" düğmesi, ya da ajanın ``request_mcp``
   aracıyla istediği ve kullanıcının onayladığı izin; oturum günlüğüne ``mcp/enable`` yazılır),
3. ya da ajanın alt ajan profili bu sunucuyu listeler (Alt ajan erişimi): profil kalıcı bir izindir; ebeveyn oturumda
   sunucunun açık olmasına gerek yoktur (ör. zamanlanmış görevin ana oturumunda MCP kapalıyken alt ajan çalışır).
   Sunucu tanımda kapalıysa (``enabled: false``) bu da geçersizdir. Profilsiz (genel) alt ajanlar MCP görmez.

Bağlantılar tembeldir: bir sunucu ancak bir oturumda açıldığında ya da profil sahibi bir ajan çalışırken
(``agent/pre-request``'te kiralanır, tur bitince ``subagent_idle_s`` saniye sonra bırakılır) bağlanır, hiçbirinde
gerekmiyorsa kapatılır. Bağlantı koparsa üstel bekleyişle yeniden denenir.

Araçlar ``ctx.tools`` içine ``mcp<kullanıcı>__<sunucu>__<araç>`` adıyla kaydedilir ve
``ToolRegistry.add_filter`` ile ajan bazında süzülür (gizlenen araç çağrılamaz da).

Yönetici yalnızca politikayı ayarlar (plugin ``config``): ``allow_stdio``, ``allowed_hosts``
(HTTP sunucular için izinli adres kalıpları, boşsa hepsi), ``max_servers_per_user``.

Güvenlik notları: stdio sunucuları ayrı süreç olarak çalışır. Genel sandbox açıksa (``sandbox.mode``: auto/bwrap/seatbelt)
süreç, ajanlarla aynı yol sınırına tabidir: yalnızca kullanıcının çalışma dizinini (cwd, ``HOME`` ve ``TMPDIR`` oraya
alınır) ve sunucu tanımındaki ``paths`` klasörlerini (altları dahil; okuma/yazma ayrı) görür; harness veri dizini ve başka
yollar işletim sistemi düzeyinde reddedilir. Ağ sunucu başına ``allow_network`` ile, yönetici tarafından
``stdio_allow_network: false`` ile kapatılır. Sandbox yoksa süreç kısıtsız çalışır (uyarı loglanır, arayüzde "kısıtsız"
rozeti görünür); ``stdio_require_sandbox: true`` bunu engeller, ``sandbox_stdio: false`` sarmalamayı kapatır.
Sandbox yokken ``allow_stdio`` kullanıcıya harness kullanıcısının tüm yetkisiyle komut çalıştırma imkânı verir
(harness veri dizinini de okuyabilir); güvenilmeyen kullanıcılar için ``allow_stdio: false`` yapın.
Alt sürecin ortamından ``HARNESS_*`` ve ``*API_KEY*`` silinir; sunucuya yalnızca kullanıcının ``env`` alanına
yazdıkları verilir. Tanımlardaki değerler harfi harfine kullanılır (``${...}`` genişletmesi yoktur; aksi halde
kullanıcı sunucu ortamındaki gizli değerleri okuyabilirdi). Token'lar dosyada düz metindir (0600); arayüz bunları geri
göstermez.

Testler için ``mcp_http_transport`` adlı isteğe bağlı servis httpx taşıyıcısı verir.
"""
from __future__ import annotations

import asyncio
import contextlib
import html
import json
import logging
import os
import secrets
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from harness import mcpoauth
from harness.diffutil import changes
from harness.mcpclient import (
    Client, HttpClient, McpAuthRequired, McpError, PathEntry, ServerConfig, StdioClient, clean_schema, local_name, match, render_result,
)
from starlette.requests import Request
from starlette.responses import HTMLResponse

from harness.plugins.gateway import RpcError
from harness.plugins.shell import safe_env
from harness.plugins.tools import Tool, ToolExecution, ToolResult, add_tool, tool

name = "mcp"
inject = ("tools", "system_prompt", "sessions", "approval", "agents", "gateway")
log = logging.getLogger("harness.mcp")

MASK = "••••••"
MAX_BACKOFF = 60.0
CHOICES = [{"id": "allow", "label": "İzin ver", "primary": True}, {"id": "deny", "label": "Reddet", "danger": True}]


class Config(BaseModel):
    allow_stdio: bool = True
    allowed_hosts: list[str] = Field(default_factory=list)
    max_servers_per_user: int = Field(10, ge=1)
    subagent_idle_s: float = Field(30.0, ge=0)    # profil sahibi ajanın turu bitince bağlantı bu kadar daha açık kalır
    # stdio sunucuları genel sandbox'a (sandbox.mode) göre sarılır: yalnızca kullanıcının çalışma dizinini ve sunucu
    # tanımındaki klasörleri görür. Sandbox yoksa: stdio_require_sandbox=false → kısıtsız çalışır (uyarıyla), true → başlamaz.
    sandbox_stdio: bool = True
    stdio_require_sandbox: bool = False
    stdio_allow_network: bool = True              # false = hiçbir stdio sunucusunun ağı olmaz (sunucudaki allow_network'ten bağımsız)


def root_of(agent):
    while agent.parent is not None:
        agent = agent.parent
    return agent


def _short_errors(exc: ValidationError) -> str:
    return "; ".join(f"{'.'.join(str(p) for p in e['loc']) or 'sunucu'}: {e['msg']}" for e in exc.errors())


# ------------------------------------------------------------ kullanıcı dosyaları
class UserStore:
    """``<data>/mcp_users/<id>.json``: ``{"servers": {id: {...}}, "profiles": {profil: [id, ...]}}``."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self._cache: dict[int, dict[str, Any]] = {}

    def _path(self, uid: int) -> Path:
        return self.root / f"{int(uid)}.json"

    def _data(self, uid: int) -> dict[str, Any]:
        if uid in self._cache:
            return self._cache[uid]
        data: dict[str, Any] = {"servers": {}, "profiles": {}, "oauth": {}}
        p = self._path(uid)
        if p.exists():
            try:
                raw = json.loads(p.read_text(encoding="utf-8"))
                data["servers"] = dict(raw.get("servers") or {})
                data["profiles"] = {k: list(v) for k, v in (raw.get("profiles") or {}).items()}
                data["oauth"] = {k: dict(v) for k, v in (raw.get("oauth") or {}).items() if isinstance(v, dict)}
            except (OSError, ValueError, AttributeError, TypeError):
                log.warning("MCP kullanıcı dosyası okunamadı: %s", p)
        self._cache[uid] = data
        return data

    def _save(self, uid: int) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        os.chmod(self.root, 0o700)
        p = self._path(uid)
        tmp = p.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(self._cache[uid], f, ensure_ascii=False, indent=2)
        os.replace(tmp, p)

    def servers(self, uid: int) -> dict[str, ServerConfig]:
        out: dict[str, ServerConfig] = {}
        for sid, raw in self._data(uid)["servers"].items():
            try:
                out[sid] = ServerConfig.model_validate(raw)
            except ValidationError as exc:
                log.warning("MCP sunucu tanımı geçersiz (%s/%s): %s", uid, sid, _short_errors(exc))
        return out

    def get(self, uid: int, sid: str | None) -> ServerConfig | None:
        return self.servers(uid).get(sid or "")

    def put(self, uid: int, cfg: ServerConfig) -> None:
        self._data(uid)["servers"][cfg.id] = cfg.model_dump()
        self._save(uid)

    def delete(self, uid: int, sid: str) -> None:
        data = self._data(uid)
        data["servers"].pop(sid, None)
        data["oauth"].pop(sid, None)
        for name_, ids in list(data["profiles"].items()):
            left = [i for i in ids if i != sid]
            if left:
                data["profiles"][name_] = left
            else:
                del data["profiles"][name_]
        self._save(uid)

    def oauth(self, uid: int, sid: str) -> dict[str, Any] | None:
        """Sunucunun OAuth kaydı (istemci kimliği + uç noktalar + belirteçler). Arayüze asla gönderilmez."""
        return self._data(uid)["oauth"].get(sid)

    def set_oauth(self, uid: int, sid: str, rec: dict[str, Any] | None) -> None:
        data = self._data(uid)
        if rec:
            data["oauth"][sid] = rec
        else:
            data["oauth"].pop(sid, None)
        self._save(uid)

    def profiles(self, uid: int) -> dict[str, list[str]]:
        return self._data(uid)["profiles"]

    def set_profile(self, uid: int, profile: str, ids: list[str]) -> None:
        data = self._data(uid)
        if ids:
            data["profiles"][profile] = list(dict.fromkeys(ids))
        else:
            data["profiles"].pop(profile, None)
        self._save(uid)


# ------------------------------------------------------------------- araçlar
class _FreeArgs(BaseModel):
    """MCP araçlarının argümanları: doğrulamayı MCP sunucusu yapar."""
    model_config = ConfigDict(extra="allow")


@dataclass
class McpTool(Tool):
    input_schema: dict[str, Any] = field(default_factory=dict)
    mcp_owner: int = 0
    mcp_server: str = ""

    def schema(self) -> dict[str, Any]:
        return {"type": "function",
                "function": {"name": self.name, "description": self.description, "parameters": self.input_schema}}


# ----------------------------------------------------------------- bağlantılar
class ServerRunner:
    """Tek bir (kullanıcı, sunucu) çiftinin bağlantı döngüsü ve araç kaydı."""

    def __init__(self, svc: "McpService", uid: int, cfg: ServerConfig) -> None:
        self.svc = svc
        self.uid = uid
        self.cfg = cfg
        self.state = "starting"          # starting | connected | reconnecting | error | stopped
        self.error: str | None = None
        self.connected_at: float | None = None
        self.client: Client | None = None
        self.sandboxed: bool | None = None          # stdio: süreç sandbox içinde mi (bağlanınca belli olur)
        self.tool_names: list[str] = []
        self.instructions = ""
        self._task: asyncio.Task | None = None
        self._disposers: list[Any] = []
        self._wake = asyncio.Event()

    def status(self) -> dict[str, Any]:
        return {"state": self.state, "error": self.error, "tools": list(self.tool_names),
                "connected_at": self.connected_at, "sandboxed": self.sandboxed,
                "server": (self.client.server_info if self.client else {}) or {}}

    def start(self) -> None:
        self._task = asyncio.create_task(self._run(), name=f"mcp-{self.uid}-{self.cfg.id}")

    async def stop(self) -> None:
        task, self._task = self._task, None
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        await self._teardown()
        self.state = "stopped"

    async def _set(self, state: str) -> None:
        if state != self.state:
            self.state = state
            await self.svc.ctx.emit("mcp/changed", self.uid)

    async def _run(self) -> None:
        backoff = 1.0
        while True:
            try:
                await self._session()
            except asyncio.CancelledError:
                raise
            except McpAuthRequired:
                # yeniden denemek işe yaramaz: kullanıcı giriş yapınca (oauth_callback) bağlantı yeniden kurulur
                self.error = "giriş gerekli: MCP sayfasından \"Giriş yap\" ile hesabını bağla"
                self.connected_at = None
                await self._teardown()
                await self._set("auth")
                return
            except Exception as exc:
                self.error = f"{type(exc).__name__}: {exc}"
                log.warning("MCP '%s' (kullanıcı %s) bağlantı hatası: %s", self.cfg.id, self.uid, self.error)
                if self.state == "connected":  # sağlıklı bağlanmış oturum koptu: hemen tekrar dene
                    backoff = 1.0
            finally:
                await self._teardown()
            await self._set("reconnecting" if self.connected_at else "error")
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, MAX_BACKOFF)

    def _make_client(self) -> Client:
        cfg = self.cfg
        if cfg.transport == "stdio":
            workspace = self.svc.ctx.workspace.for_user(self.uid)
            sandbox = self.svc.sandbox()
            if self.svc.config.sandbox_stdio and sandbox is not None and sandbox.confined:
                # süreç yalnızca kullanıcının çalışma dizinini ve sunucu tanımındaki klasörleri görür
                binds = [(str(workspace), True)] + [(e.path, e.write) for e in cfg.paths if Path(e.path).exists()]
                net = cfg.allow_network and self.svc.config.stdio_allow_network
                tmp = workspace / ".tmp"
                tmp.mkdir(exist_ok=True)
                env = safe_env(self.svc.ctx.settings, {"HOME": str(workspace), "TMPDIR": str(tmp), **cfg.env})
                self.sandboxed = True
                return StdioClient(cfg, env, str(workspace),
                                   wrap=lambda argv: sandbox.wrap(argv, workspace, binds, allow_network=net))
            if self.svc.config.stdio_require_sandbox:
                raise McpError("stdio sunucuları sandbox olmadan çalıştırılamaz (yönetici: mcp.stdio_require_sandbox); "
                               "sandbox.mode'u auto/bwrap/seatbelt yapın")
            if sandbox is not None and not sandbox.confined:
                log.warning("MCP '%s' (kullanıcı %s): sandbox yok, stdio süreci KISITSIZ çalışıyor", cfg.id, self.uid)
            self.sandboxed = False
            return StdioClient(cfg, safe_env(self.svc.ctx.settings, dict(cfg.env)), str(workspace))
        return HttpClient(cfg, dict(cfg.headers), self.svc.http_transport, auth=self.svc.oauth_session(self.uid, cfg.id))

    async def _on_notification(self, method: str, params: dict[str, Any]) -> None:
        if method == "notifications/tools/list_changed":
            self._wake.set()

    async def _session(self) -> None:
        self.svc.check_policy(self.cfg)
        client = self._make_client()
        client.on_notification = self._on_notification
        self.client = client
        self._wake.clear()
        await asyncio.wait_for(client.start(), self.cfg.startup_timeout)
        await client.initialize(self.cfg.startup_timeout)
        self.instructions = client.instructions
        await self._sync_tools(client)
        self.error, self.connected_at = None, time.time()
        await self._set("connected")
        log.info("MCP '%s' (kullanıcı %s) bağlandı: %d araç", self.cfg.id, self.uid, len(self.tool_names))
        while not client.closed.is_set():
            waiter = asyncio.create_task(self._wake.wait())
            closer = asyncio.create_task(client.closed.wait())
            try:
                await asyncio.wait({waiter, closer}, return_when=asyncio.FIRST_COMPLETED)
            finally:
                waiter.cancel()
                closer.cancel()
            if self._wake.is_set() and not client.closed.is_set():
                self._wake.clear()
                await self._sync_tools(client)
        raise McpError("bağlantı koptu")

    def _drop_tools(self) -> None:
        while self._disposers:
            with contextlib.suppress(Exception):
                self._disposers.pop()()
        self.tool_names = []

    async def _teardown(self) -> None:
        self._drop_tools()
        client, self.client = self.client, None
        if client is not None:
            with contextlib.suppress(Exception):
                await asyncio.shield(client.close())

    async def _sync_tools(self, client: Client) -> None:
        listed = await client.list_tools(self.cfg.startup_timeout)
        self._drop_tools()
        registry = self.svc.ctx.tools
        owner = self.svc.ctx.plugin.id if self.svc.ctx.plugin else "mcp"
        for spec in listed:
            orig = spec.get("name")
            if not isinstance(orig, str) or not orig:
                continue
            if self.cfg.tools_allow and not match(self.cfg.tools_allow, orig):
                continue
            if match(self.cfg.tools_deny, orig):
                continue
            hint = (spec.get("annotations") or {}).get("readOnlyHint") is True
            read_only = match(self.cfg.read_only_tools, orig) or (self.cfg.trust_read_only_hint and hint)
            desc = (spec.get("description") or spec.get("title") or orig).strip()
            tool_ = McpTool(
                name=local_name(self.uid, self.cfg.id, orig), description=f"[MCP:{self.cfg.id}] {desc}",
                parameters=_FreeArgs, execute=self._executor(orig), read_only=read_only, owner=owner,
                input_schema=clean_schema(spec.get("inputSchema")), mcp_owner=self.uid, mcp_server=self.cfg.id,
                deferrable=True, group=self.cfg.id, short_name=orig,
                allow_bypass=lambda agent: True,       # asıl görünürlüğü McpService.visible (profil/oturum izni) belirler
            )
            try:
                self._disposers.append(registry.register(tool_))
            except ValueError as exc:
                log.warning("MCP '%s': araç atlandı (%s)", self.cfg.id, exc)
                continue
            self.tool_names.append(tool_.name)

    def _executor(self, orig: str):
        async def run(ex: ToolExecution, args: BaseModel) -> ToolResult:
            client = self.client
            if client is None or client.closed.is_set():
                raise McpError(f"MCP sunucusu '{self.cfg.id}' şu an bağlı değil")
            ex.meta["mcp_server"] = self.cfg.id
            res = await client.call_tool(orig, args.model_dump(), self.cfg.call_timeout)
            return ToolResult(render_result(res), is_error=bool(res.get("isError")))
        return run


# ------------------------------------------------------------------- servis
class McpService:
    def __init__(self, ctx, config: Config) -> None:
        self.ctx = ctx
        self.config = config
        self.store = UserStore(ctx.data_dir / "mcp_users")
        self.http_transport = ctx.get("mcp_http_transport")
        self.runners: dict[tuple[int, str], ServerRunner] = {}
        self._leases: dict[str, tuple[int, frozenset[str]]] = {}     # profil sahibi ajan → (kullanıcı, sunucular)
        self._lease_timers: dict[str, asyncio.TimerHandle] = {}
        self._oauth_pending: dict[str, mcpoauth.Pending] = {}        # state → onay bekleyen OAuth isteği

    def sandbox(self):
        shell = self.ctx.get("shell")
        return getattr(shell, "sandbox", None)

    # --- politika
    def policy(self) -> dict[str, Any]:
        sb = self.sandbox()
        return {"allow_stdio": self.config.allow_stdio, "allowed_hosts": list(self.config.allowed_hosts),
                "max_servers_per_user": self.config.max_servers_per_user,
                "stdio_sandboxed": bool(self.config.sandbox_stdio and sb is not None and sb.confined),
                "stdio_require_sandbox": self.config.stdio_require_sandbox,
                "stdio_allow_network": self.config.stdio_allow_network}

    def check_policy(self, cfg: ServerConfig) -> None:
        if cfg.transport == "stdio":
            if not self.config.allow_stdio:
                raise ValueError("stdio sunucuları yönetici tarafından kapatılmış; yalnızca HTTP sunucu eklenebilir")
            return
        u = urlparse(cfg.url or "")
        if u.scheme not in ("http", "https") or not u.hostname:
            raise ValueError("adres http:// ya da https:// ile başlamalı")
        if self.config.allowed_hosts and not match(self.config.allowed_hosts, u.hostname.lower()):
            raise ValueError(f"bu adrese izin verilmiyor: {u.hostname} (izinli: {', '.join(self.config.allowed_hosts)})")

    def check_paths(self, uid: int, cfg: ServerConfig) -> list:
        """stdio sunucusunun klasörleri: yol var olmalı; kök dizin, harness veri dizini ve grantable_roots dışı reddedilir."""
        if cfg.transport != "stdio" or not cfg.paths:
            return []
        access = self.ctx.get("access")
        if access is None:
            raise ValueError("klasör erişimi eklentisi (access) kapalı; sunucuya klasör tanımlanamaz")
        return [PathEntry(**e) for e in access.validate_paths(uid, [e.model_dump() for e in cfg.paths])]

    # --- tanım yönetimi
    @staticmethod
    def public(cfg: ServerConfig) -> dict[str, Any]:
        d = cfg.model_dump()
        d["env"] = {k: (MASK if v else "") for k, v in cfg.env.items()}
        d["headers"] = {k: (MASK if v else "") for k, v in cfg.headers.items()}
        return d

    def list_servers(self, uid: int) -> list[dict[str, Any]]:
        out = []
        for sid, cfg in self.store.servers(uid).items():
            r = self.runners.get((uid, sid))
            st = r.status() if r else {"state": "stopped", "error": None, "tools": [], "connected_at": None, "server": {},
                                       "sandboxed": None}
            rec = self.store.oauth(uid, sid)
            out.append({**self.public(cfg), "runtime": st, "oauth": {"logged_in": bool(rec and rec.get("tokens"))}})
        return sorted(out, key=lambda s: s["id"])

    async def save_server(self, uid: int, data: Any) -> dict[str, Any]:
        if not isinstance(data, dict):
            raise ValueError("geçersiz sunucu tanımı")
        old = self.store.get(uid, data.get("id"))
        data = dict(data)
        for key in ("env", "headers"):
            merged = dict(data.get(key) or {})
            for k, v in merged.items():
                if v == MASK:  # arayüz gizli değeri geri göndermez: eskisini koru
                    merged[k] = (getattr(old, key) if old else {}).get(k, "")
            data[key] = merged
        try:
            cfg = ServerConfig.model_validate(data)
        except ValidationError as exc:
            raise ValueError(_short_errors(exc)) from None
        self.check_policy(cfg)
        cfg.paths = self.check_paths(uid, cfg)
        if old is not None and old.url != cfg.url:
            self.store.set_oauth(uid, cfg.id, None)          # belirteçler eski adrese aitti
        if old is None and len(self.store.servers(uid)) >= self.config.max_servers_per_user:
            raise ValueError(f"en fazla {self.config.max_servers_per_user} sunucu tanımlanabilir")
        self.store.put(uid, cfg)
        await self.sync_user(uid)
        await self.ctx.emit("mcp/changed", uid)
        return self.public(cfg)

    async def add_proposed(self, uid: int, cfg: ServerConfig) -> None:
        if self.store.get(uid, cfg.id) is not None:
            raise ValueError(f"'{cfg.id}' zaten tanımlı")
        await self.save_server(uid, cfg.model_dump())

    async def remove_server(self, uid: int, sid: str) -> None:
        if self.store.get(uid, sid) is None:
            raise ValueError(f"sunucu yok: {sid}")
        self.store.delete(uid, sid)
        for a in self.ctx.agents.agents.values():
            if a.parent is None and a.session.owner_id == uid:
                a.mcp_active.discard(sid)
        await self.sync_user(uid)
        await self.ctx.emit("mcp/changed", uid)

    async def set_enabled(self, uid: int, sid: str, enabled: bool) -> None:
        cfg = self.store.get(uid, sid)
        if cfg is None:
            raise ValueError(f"sunucu yok: {sid}")
        cfg.enabled = enabled
        self.store.put(uid, cfg)
        await self.sync_user(uid)
        await self.ctx.emit("mcp/changed", uid)

    async def reconnect(self, uid: int, sid: str) -> None:
        r = self.runners.pop((uid, sid), None)
        if r is not None:
            await r.stop()
        await self.sync_user(uid)
        await self.ctx.emit("mcp/changed", uid)

    async def test(self, uid: int, sid: str) -> dict[str, Any]:
        """Kayıtlı tanımla tek seferlik bağlanıp araçları listeler (oturumdan bağımsız)."""
        cfg = self.store.get(uid, sid)
        if cfg is None:
            raise ValueError(f"sunucu yok: {sid}")
        try:
            self.check_policy(cfg)
            runner = ServerRunner(self, uid, cfg)
            client = runner._make_client()
            try:
                await asyncio.wait_for(client.start(), cfg.startup_timeout)
                await client.initialize(cfg.startup_timeout)
                tools = await client.list_tools(cfg.startup_timeout)
                return {"ok": True, "server": client.server_info,
                        "tools": [{"name": t.get("name"), "description": (t.get("description") or "")[:200]} for t in tools]}
            finally:
                with contextlib.suppress(Exception):
                    await client.close()
        except Exception as exc:
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    # --- OAuth
    def oauth_session(self, uid: int, sid: str) -> mcpoauth.OAuthSession:
        return mcpoauth.OAuthSession(lambda: self.store.oauth(uid, sid), lambda rec: self.store.set_oauth(uid, sid, rec),
                                     self.http_transport)

    async def oauth_start(self, uid: int, sid: str, origin: str) -> dict[str, Any]:
        """Tarayıcıda açılacak yetkilendirme adresini hazırlar (keşif, istemci kaydı, PKCE)."""
        cfg = self.store.get(uid, sid)
        if cfg is None:
            raise ValueError(f"sunucu yok: {sid}")
        if cfg.transport != "http":
            raise ValueError("OAuth yalnızca HTTP sunucular için")
        self.check_policy(cfg)
        o = urlparse(origin or "")
        if o.scheme not in ("http", "https") or not o.hostname or o.path not in ("", "/"):
            raise ValueError("geçersiz adres (origin)")
        redirect_uri = f"{o.scheme}://{o.netloc}{mcpoauth.CALLBACK_PATH}"
        for k, st in list(self._oauth_pending.items()):
            if st.expired:
                del self._oauth_pending[k]
        try:
            async with mcpoauth.new_http(self.http_transport) as http:
                www = await mcpoauth.probe(http, cfg.url, cfg.headers)
                meta = await mcpoauth.discover(http, cfg.url, www)
                old = self.store.oauth(uid, sid) or {}
                same = (old.get("client_id") and old.get("redirect_uri") == redirect_uri
                        and old.get("authorization_endpoint") == meta["authorization_endpoint"])
                client = ({"client_id": old["client_id"], **({"client_secret": old["client_secret"]} if old.get("client_secret") else {})}
                          if same else await mcpoauth.register_client(http, meta, redirect_uri))
        except mcpoauth.McpOAuthError as exc:
            raise ValueError(str(exc)) from None
        rec = {**meta, **client, "redirect_uri": redirect_uri, "resource": cfg.url}
        if old.get("tokens") and same:
            rec["tokens"] = old["tokens"]
        verifier, challenge = mcpoauth.new_pkce()
        state = secrets.token_urlsafe(32)
        self._oauth_pending[state] = mcpoauth.Pending(uid, sid, verifier, rec)
        return {"url": mcpoauth.authorize_url(rec, challenge, state)}

    async def oauth_callback(self, state: str, code: str, error: str = "") -> tuple[bool, str]:
        """Tarayıcı geri dönüşü. Çerez gerekmez (çapraz site yönlendirmede SameSite=Strict çerezi gelmez):
        kullanıcıyı bellekteki tek kullanımlık ``state`` kaydı belirler."""
        pending = self._oauth_pending.pop(state or "", None)
        if pending is None or pending.expired:
            return False, "Geçersiz ya da süresi dolmuş istek. MCP sayfasından yeniden 'Giriş yap' de."
        if error or not code:
            return False, f"Yetkilendirme tamamlanmadı: {error or 'kod gelmedi'}"
        if self.store.get(pending.uid, pending.sid) is None:
            return False, "Sunucu artık tanımlı değil."
        try:
            async with mcpoauth.new_http(self.http_transport) as http:
                tokens = await mcpoauth.exchange_code(http, pending.rec, code, pending.verifier)
        except mcpoauth.McpOAuthError as exc:
            return False, str(exc)
        self.store.set_oauth(pending.uid, pending.sid, {**pending.rec, "tokens": tokens})
        await self.reconnect(pending.uid, pending.sid)
        return True, f"'{pending.sid}' sunucusuna giriş yapıldı."

    async def oauth_logout(self, uid: int, sid: str) -> None:
        if self.store.get(uid, sid) is None:
            raise ValueError(f"sunucu yok: {sid}")
        self.store.set_oauth(uid, sid, None)
        await self.reconnect(uid, sid)

    def set_profile(self, uid: int, profile: str, ids: list[str]) -> None:
        known = self.store.servers(uid)
        bad = [i for i in ids if i not in known]
        if bad:
            raise ValueError(f"sunucu yok: {', '.join(bad)}")
        self.store.set_profile(uid, profile, ids)

    # --- bağlantı yaşam döngüsü
    async def sync_user(self, uid: int) -> None:
        """Kullanıcının açık oturumlarında etkin olan sunucular bağlı, diğerleri kapalı olsun."""
        wanted: set[str] = set()
        for a in self.ctx.agents.agents.values():
            if a.parent is None and a.session.owner_id == uid:
                wanted |= set(getattr(a, "mcp_active", ()))
        for owner, sids in self._leases.values():
            if owner == uid:
                wanted |= sids
        servers = self.store.servers(uid)
        want = {sid for sid in wanted if sid in servers and servers[sid].enabled}
        for (u, sid), r in list(self.runners.items()):
            if u == uid and (sid not in want or r.cfg != servers[sid]):
                del self.runners[(u, sid)]
                await r.stop()
        for sid in want:
            if (uid, sid) not in self.runners:
                r = ServerRunner(self, uid, servers[sid])
                self.runners[(uid, sid)] = r
                r.start()

    async def shutdown(self) -> None:
        for h in self._lease_timers.values():
            h.cancel()
        self._lease_timers.clear()
        self._leases.clear()
        for r in list(self.runners.values()):
            await r.stop()
        self.runners.clear()

    # --- oturum izinleri
    def load(self, agent) -> None:
        agent.mcp_active = set()
        if agent.parent is not None:
            return
        for ev in agent.session.events:
            if ev["type"] == "mcp/enable":
                agent.mcp_active.add(ev["data"]["server"])
            elif ev["type"] == "mcp/disable":
                agent.mcp_active.discard(ev["data"]["server"])

    def profile_servers(self, agent, uid: int) -> set[str]:
        """Ajanın alt ajan profilinin listelediği, tanımda açık sunucular (profil yoksa boş)."""
        profile = getattr(agent, "profile", None)
        if not profile or agent.session.owner_id != uid:
            return set()
        servers = self.store.servers(uid)
        return {sid for sid in self.store.profiles(uid).get(profile["name"], []) if sid in servers and servers[sid].enabled}

    def agent_can_use(self, agent, uid: int, sid: str) -> bool:
        if agent.session.owner_id != uid:
            return False
        if sid in self.profile_servers(agent, uid):      # profil izni kalıcıdır: ebeveyn/oturum durumundan bağımsız
            return True
        if agent.parent is None:                         # ana oturum: oturumda açılmış olmalı
            return sid in getattr(agent, "mcp_active", ())
        return False                                     # profilsiz ya da profilde olmayan alt ajan

    # --- profil sahibi ajanlar için bağlantı kirası
    async def _wait_connected(self, uid: int, sids, timeout: float) -> None:
        deadline = time.time() + timeout
        while time.time() < deadline:
            pending = [r for sid in sids if (r := self.runners.get((uid, sid))) is not None
                       and r.state in ("starting", "reconnecting")]
            if not pending:
                return
            await asyncio.sleep(0.05)

    async def acquire_lease(self, agent) -> None:
        """Profil sahibi ajan çalışmaya başlarken, profilindeki sunucuları bağlar (bağlanmasını bekler)."""
        uid = agent.session.owner_id
        sids = frozenset(self.profile_servers(agent, uid))
        timer = self._lease_timers.pop(agent.id, None)
        if timer is not None:
            timer.cancel()
        if not sids:
            self._leases.pop(agent.id, None)
            return
        fresh = self._leases.get(agent.id) != (uid, sids)
        self._leases[agent.id] = (uid, sids)
        if fresh:
            await self.sync_user(uid)
            startup = max((self.store.get(uid, sid).startup_timeout for sid in sids), default=0)
            await self._wait_connected(uid, sids, startup + 2)
            await self.ctx.emit("mcp/changed", uid)

    def release_lease(self, agent) -> None:
        """Tur bitti: bağlantı ``subagent_idle_s`` sonra bırakılır (art arda gelen görevlerde yeniden bağlanmamak için)."""
        if agent.id not in self._leases:
            return
        old = self._lease_timers.pop(agent.id, None)
        if old is not None:
            old.cancel()
        delay = self.config.subagent_idle_s
        if delay <= 0:
            self.ctx.spawn(self._drop_lease(agent.id), name=f"mcp-lease-{agent.id}")
            return
        loop = asyncio.get_running_loop()
        self._lease_timers[agent.id] = loop.call_later(
            delay, lambda: self.ctx.spawn(self._drop_lease(agent.id), name=f"mcp-lease-{agent.id}"))

    async def _drop_lease(self, agent_id: str) -> None:
        self._lease_timers.pop(agent_id, None)
        lease = self._leases.pop(agent_id, None)
        if lease is not None:
            await self.sync_user(lease[0])
            await self.ctx.emit("mcp/changed", lease[0])

    def visible(self, agent, t: Tool) -> bool:
        if not isinstance(t, McpTool):
            return True
        if agent is None:  # ajansız listeleme (harness_inspect vb.) kullanıcı sunucularını göstermez
            return False
        return self.agent_can_use(agent, t.mcp_owner, t.mcp_server)

    async def activate(self, agent, sid: str, *, by: str) -> dict[str, Any]:
        root = root_of(agent)
        uid = root.session.owner_id
        cfg = self.store.get(uid, sid)
        if cfg is None or not cfg.enabled:
            raise ValueError(f"sunucu yok ya da kapalı: {sid}")
        if sid not in root.mcp_active:
            root.mcp_active.add(sid)
            await self.ctx.sessions.append(root.session, "mcp/enable", {"server": sid, "by": by})
        await self.sync_user(uid)
        runner = self.runners.get((uid, sid))
        deadline = time.time() + cfg.startup_timeout + 2
        while runner is not None and runner.state in ("starting", "reconnecting") and time.time() < deadline:
            await asyncio.sleep(0.05)
        await self.ctx.emit("mcp/changed", uid)
        return runner.status() if runner else {"state": "stopped", "error": None, "tools": []}

    async def deactivate(self, agent, sid: str, *, by: str) -> None:
        root = root_of(agent)
        if sid in root.mcp_active:
            root.mcp_active.discard(sid)
            await self.ctx.sessions.append(root.session, "mcp/disable", {"server": sid, "by": by})
        await self.sync_user(root.session.owner_id)
        await self.ctx.emit("mcp/changed", root.session.owner_id)

    def session_view(self, agent) -> list[dict[str, Any]]:
        root = root_of(agent)
        uid = root.session.owner_id
        out = []
        for s in self.list_servers(uid):
            out.append({"id": s["id"], "description": s["description"], "transport": s["transport"],
                        "enabled": s["enabled"], "active": s["id"] in root.mcp_active,
                        "state": s["runtime"]["state"], "error": s["runtime"]["error"],
                        "tools": len(s["runtime"]["tools"])})
        return out


# ------------------------------------------------------------- ajan araçları
def _describe(cfg: ServerConfig) -> str:
    if cfg.transport == "stdio":
        return " ".join([cfg.command or "", *cfg.args]).strip()
    return cfg.url or ""


class RequestArgs(BaseModel):
    server: str = Field(description="Kullanıcının tanımlı MCP sunucusunun id'si (mcp_status ile görülür)")
    reason: str = Field("", description="Kullanıcıya gösterilecek kısa gerekçe")


@tool(description="Kullanıcının tanımlı bir MCP sunucusunu bu oturumda açması için izin ister. Onaylanırsa "
                  "sunucunun araçları sonraki adımdan itibaren kullanılabilir olur.", read_only=True)
async def request_mcp(ex: ToolExecution, args: RequestArgs) -> str:
    agent = ex.agent
    svc: McpService = agent.ctx.mcp
    if agent.parent is not None or not agent.interactive:
        raise PermissionError("bu oturum MCP izni isteyemez; erişim kullanıcı tarafından önceden verilmeli "
                              "(alt ajanlar için alt ajan profilinde tanımlanır)")
    uid = agent.session.owner_id
    cfg = svc.store.get(uid, args.server)
    if cfg is None or not cfg.enabled:
        raise ValueError(f"'{args.server}' adında açık bir MCP sunucusu tanımlı değil")
    if args.server in root_of(agent).mcp_active:
        return f"'{args.server}' bu oturumda zaten açık."
    decision = await agent.ctx.approval.ask(
        agent, kind="mcp", call_id=ex.call_id, title=f"MCP sunucusunu bu oturumda aç: {cfg.id}",
        detail={"sunucu": cfg.id, "tür": cfg.transport, "çalıştırılacak/adres": _describe(cfg),
                "gerekçe": args.reason or "-"}, choices=CHOICES)
    if decision != "allow":
        ex.meta.setdefault("mcp", []).append(f"{cfg.id}: reddedildi")
        return f"Kullanıcı '{cfg.id}' sunucusunu açmayı kabul etmedi."
    status = await svc.activate(agent, cfg.id, by="onay")
    ex.meta.setdefault("mcp", []).append(f"{cfg.id}: oturum boyunca açıldı")
    if status["state"] == "connected":
        return f"'{cfg.id}' açıldı: {len(status['tools'])} araç kullanılabilir (bir sonraki adımda araç listesinde görünür)."
    return f"'{cfg.id}' açıldı ama bağlanamadı: {status.get('error') or status['state']}"


@tool(description="Kullanıcının tanımlı MCP sunucularını ve bu oturumda açık olup olmadıklarını listeler.", read_only=True)
async def mcp_status(ex: ToolExecution) -> Any:
    svc: McpService = ex.agent.ctx.mcp
    return [{"id": s["id"], "açıklama": s["description"], "tür": s["transport"], "tanımda açık": s["enabled"],
             "bu oturumda açık": s["active"], "durum": s["state"], "araç sayısı": s["tools"]}
            for s in svc.session_view(ex.agent)]


class ProposeArgs(BaseModel):
    id: str = Field(description="Küçük harf, rakam, - ve _ ile kısa ad")
    transport: str = Field("stdio", description="stdio ya da http")
    command: str | None = Field(None, description="stdio için çalıştırılacak komut, örn. npx")
    args: list[str] = Field(default_factory=list, description="stdio için komut argümanları")
    url: str | None = Field(None, description="http için sunucu adresi")
    description: str = Field("", description="Sunucunun ne işe yaradığı")
    reason: str = Field("", description="Kullanıcıya gösterilecek gerekçe")


@tool(description="Kullanıcının MCP sunucu listesine yeni bir sunucu eklemeyi önerir. Token/parola VERME: onaylanırsa "
                  "sunucu kaydedilir, kullanıcı gerekli token'ları MCP sayfasından kendisi girer. Eklemek "
                  "sunucuyu açmaz; açmak için ayrıca request_mcp gerekir.", read_only=True, mutates=True)
async def propose_mcp_server(ex: ToolExecution, args: ProposeArgs) -> str:
    agent = ex.agent
    svc: McpService = agent.ctx.mcp
    if agent.parent is not None or not agent.interactive:
        raise PermissionError("bu oturum sunucu ekleme önerisi yapamaz")
    uid = agent.session.owner_id
    try:
        cfg = ServerConfig(id=args.id, transport=args.transport, command=args.command, args=args.args, url=args.url,
                           description=args.description)
        svc.check_policy(cfg)
    except ValidationError as exc:
        raise ValueError(_short_errors(exc)) from None
    if svc.store.get(uid, cfg.id) is not None:
        raise ValueError(f"'{cfg.id}' zaten tanımlı; ayarlarını değiştirmek için update_mcp_server kullan")
    decision = await agent.ctx.approval.ask(
        agent, kind="mcp", call_id=ex.call_id, title=f"MCP sunucusu ekle: {cfg.id}",
        detail={"sunucu": cfg.id, "tür": cfg.transport, "çalıştırılacak/adres": _describe(cfg),
                "açıklama": cfg.description or "-", "gerekçe": args.reason or "-"}, choices=CHOICES)
    if decision != "allow":
        return f"Kullanıcı '{cfg.id}' sunucusunu eklemeyi kabul etmedi."
    await svc.add_proposed(uid, cfg)
    return (f"'{cfg.id}' kaydedildi ama bu oturumda henüz açık değil. Token gerekiyorsa kullanıcı MCP "
            f"sayfasından girer; sonra request_mcp ile açabilirsin.")


class UpdateArgs(BaseModel):
    server: str = Field(description="Güncellenecek MCP sunucusunun id'si (mcp_status ile görülür)")
    description: str | None = Field(None, description="Yeni açıklama")
    command: str | None = Field(None, description="stdio sunucusu için yeni komut")
    args: list[str] | None = Field(None, description="stdio için yeni argüman listesi (tamamı)")
    url: str | None = Field(None, description="http sunucusu için yeni adres")
    tools_allow: list[str] | None = Field(None, description="Yalnızca bu araçlar (kalıp; [] = hepsi)")
    tools_deny: list[str] | None = Field(None, description="Bu araçlar hariç (kalıp)")
    read_only_tools: list[str] | None = Field(None, description="Salt okunur sayılacak araçlar (kalıp; onay istemez)")
    enabled: bool | None = Field(None, description="Sunucu tanımda açık mı")
    reason: str = Field("", description="Kullanıcıya gösterilecek gerekçe")


_UPDATABLE = ("description", "command", "args", "url", "tools_allow", "tools_deny", "read_only_tools", "enabled")


@tool(description="Kullanıcının var olan bir MCP sunucusunun ayarlarını değiştirir (açıklama, komut/argüman ya da adres, "
                  "araç süzgeçleri, açık/kapalı). Her zaman kullanıcı onayı ister; onay kartında eski ve yeni değerler "
                  "gösterilir. Token/ortam değişkeni/başlık DEĞİŞTİRİLEMEZ (kullanıcı MCP sayfasından girer); tür "
                  "değişmez. Yeni sunucu için propose_mcp_server kullan.", read_only=True, mutates=True)
async def update_mcp_server(ex: ToolExecution, args: UpdateArgs) -> str:
    agent = ex.agent
    svc: McpService = agent.ctx.mcp
    if agent.parent is not None or not agent.interactive:
        raise PermissionError("bu oturum MCP sunucusu düzenleyemez")
    uid = agent.session.owner_id
    old = svc.store.get(uid, args.server)
    if old is None:
        raise ValueError(f"'{args.server}' adında bir MCP sunucusu tanımlı değil")
    if old.transport == "stdio" and args.url is not None:
        raise ValueError("stdio sunucusunun adresi olmaz; command/args değiştirilebilir")
    if old.transport == "http" and (args.command is not None or args.args is not None):
        raise ValueError("http sunucusunun komutu olmaz; url değiştirilebilir")
    data = old.model_dump()
    for key in _UPDATABLE:
        if key in args.model_fields_set and getattr(args, key) is not None:
            data[key] = getattr(args, key)
    try:
        new = ServerConfig.model_validate(data)
        svc.check_policy(new)
    except ValidationError as exc:
        raise ValueError(_short_errors(exc)) from None
    labels = {"description": "açıklama", "command": "komut", "args": "argümanlar", "url": "adres",
              "tools_allow": "yalnızca bu araçlar", "tools_deny": "hariç araçlar",
              "read_only_tools": "salt okunur araçlar (onaysız)", "enabled": "tanımda açık"}
    diff = changes({k: getattr(old, k) for k in _UPDATABLE}, {k: getattr(new, k) for k in _UPDATABLE}, labels)
    if not diff:
        return f"'{old.id}' sunucusunda değişiklik yok."
    decision = await agent.ctx.approval.ask(
        agent, kind="mcp", call_id=ex.call_id, title=f"MCP sunucusunu güncelle: {old.id}",
        detail={"sunucu": old.id, "tür": old.transport, **diff, "gerekçe": args.reason or "-"}, choices=CHOICES)
    if decision != "allow":
        return f"Kullanıcı '{old.id}' sunucusunu güncellemeyi kabul etmedi."
    await svc.save_server(uid, new.model_dump())
    return (f"'{old.id}' güncellendi (token'lar korunur). Bu oturumda açıksa sunucu yeni ayarlarla yeniden bağlanır; "
            f"araç listesi bir sonraki adımda yenilenir.")


# --------------------------------------------------------------------- apply
async def apply(ctx, config: Config) -> None:
    svc = McpService(ctx, config)
    await ctx.provide("mcp", svc)
    ctx.effect(svc.shutdown)
    ctx.effect(ctx.tools.add_filter(svc.visible))
    add_tool(ctx, request_mcp)
    add_tool(ctx, mcp_status)
    add_tool(ctx, propose_mcp_server)
    add_tool(ctx, update_mcp_server)

    async def on_created(agent):
        svc.load(agent)
        if agent.parent is None:
            await svc.sync_user(agent.session.owner_id)

    ctx.on("agent/created", on_created)
    ctx.on("agent/pre-request", lambda agent: svc.acquire_lease(agent) if getattr(agent, "profile", None) else None)
    ctx.on("agent/turn-end", lambda agent, _finish: svc.release_lease(agent))
    for agent in list(ctx.agents.agents.values()):
        svc.load(agent)
    for uid in {a.session.owner_id for a in ctx.agents.agents.values()}:
        await svc.sync_user(uid)

    def section(agent) -> str | None:
        uid = agent.session.owner_id
        lines, closed = [], []
        for s in svc.list_servers(uid):
            if svc.agent_can_use(agent, uid, s["id"]):
                rt = s["runtime"]
                if rt["state"] == "auth":
                    lines.append(f"- {s['id']}: giriş gerekli (kullanıcı MCP sayfasından \"Giriş yap\" demeli); araçları şimdilik yok")
                    continue
                if rt["state"] != "connected":
                    lines.append(f"- {s['id']}: bağlanıyor ya da bağlı değil ({rt['state']})")
                    continue
                r = svc.runners.get((uid, s["id"]))
                line = f"- {s['id']}: {len(rt['tools'])} araç" + (f", {s['description']}" if s["description"] else "")
                if r and r.instructions:
                    line += f"\n  Sunucu notu: {r.instructions}"
                lines.append(line)
            elif s["enabled"] and agent.parent is None and agent.interactive:
                closed.append(s["id"])
        parts = []
        if lines:
            parts.append("# MCP sunucuları\nBu oturumda açık MCP sunucuları (araçları normal araçlar gibi çağır):\n"
                         + "\n".join(lines))
        if closed:
            parts.append("Kullanıcının bu oturumda KAPALI MCP sunucuları: " + ", ".join(closed[:20])
                         + ". İhtiyaç olursa request_mcp ile kullanıcıdan iste; kendiliğinden kullanamazsın.")
        deferred = [t for t in ctx.tools.deferred(agent) if getattr(t, "mcp_server", None)]
        if deferred:
            by: dict[str, list[str]] = {}
            for t in deferred:
                by.setdefault(t.group, []).append(t.short_name or t.name)
            budget, lines = 6000, []
            for sid, names_ in by.items():
                text = ", ".join(names_)
                if len(text) > budget:
                    text = text[:max(budget, 0)].rsplit(",", 1)[0] + f", … (+ daha fazlası; tool_search ile ara)"
                budget -= len(text)
                lines.append(f"- {sid}: {text}")
            parts.append("# Ertelenmiş MCP araçları\nÇok sayıda araç olduğu için aşağıdakilerin şeması henüz yüklenmedi; "
                         "çağırmadan önce tool_load ile yükle (adları bilmiyorsan tool_search ile ara). "
                         "Yalnızca işine yarayanları yükle.\n" + "\n".join(lines))
        return "\n\n".join(parts) or None

    ctx.effect(ctx.system_prompt.section("mcp", section, order=25))

    # --------------------------------------------------------------- RPC
    gw = ctx.gateway

    async def own_root(user, session_id: str):
        s = await ctx.sessions.get(session_id)
        if s is None or s.owner_id != user["id"]:
            raise RpcError("oturum bulunamadı", "not_found", 404)
        agent = await ctx.agents.open(session_id)
        if agent is None:
            raise RpcError("oturum bulunamadı", "not_found", 404)
        return root_of(agent)

    async def m_list(user) -> dict[str, Any]:
        uid = user["id"]
        subs = ctx.get("subagents")
        names = [d["name"] for d in subs.list(uid)] if subs is not None else []
        mapped = svc.store.profiles(uid)
        return {"servers": svc.list_servers(uid), "policy": svc.policy(),
                "profiles": [{"name": n, "servers": mapped.get(n, [])} for n in names]}

    async def m_save(user, server: dict[str, Any]) -> dict[str, Any]:
        return await svc.save_server(user["id"], server)

    async def m_remove(user, id: str) -> bool:
        await svc.remove_server(user["id"], id)
        return True

    async def m_set_enabled(user, id: str, enabled: bool) -> bool:
        await svc.set_enabled(user["id"], id, enabled)
        return True

    async def m_reconnect(user, id: str) -> bool:
        await svc.reconnect(user["id"], id)
        return True

    async def m_test(user, id: str) -> dict[str, Any]:
        return await svc.test(user["id"], id)

    async def m_set_profile(user, profile: str, servers: list[str]) -> bool:
        svc.set_profile(user["id"], profile, servers)
        return True

    async def m_session(user, session_id: str) -> list[dict[str, Any]]:
        return svc.session_view(await own_root(user, session_id))

    async def m_session_set(user, session_id: str, id: str, active: bool) -> dict[str, Any]:
        agent = await own_root(user, session_id)
        if active:
            status = await svc.activate(agent, id, by="kullanıcı")
            return {"state": status["state"], "error": status.get("error")}
        await svc.deactivate(agent, id, by="kullanıcı")
        return {"state": "stopped", "error": None}

    async def m_oauth_start(user, id: str, origin: str) -> dict[str, Any]:
        return await svc.oauth_start(user["id"], id, origin)

    async def m_oauth_logout(user, id: str) -> bool:
        await svc.oauth_logout(user["id"], id)
        return True

    async def oauth_callback(request: Request) -> HTMLResponse:
        q = request.query_params
        ok, msg = await svc.oauth_callback(q.get("state", ""), q.get("code", ""), q.get("error_description") or q.get("error") or "")
        page = (f'<!doctype html><meta charset="utf-8"><title>MCP girişi</title>'
                f'<body style="font:16px system-ui;max-width:32rem;margin:15vh auto;padding:0 1rem">'
                f'<h2>{"Bağlandı" if ok else "Giriş tamamlanamadı"}</h2><p>{html.escape(msg)}</p>'
                f'<p>Bu sekmeyi kapatıp harness\'e dönebilirsin.</p></body>')
        return HTMLResponse(page, status_code=200 if ok else 400, headers={
            "Cache-Control": "no-store", "Referrer-Policy": "no-referrer", "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'"})

    ctx.effect(ctx.http.route(mcpoauth.CALLBACK_PATH, oauth_callback, methods=["GET"]))
    ctx.effect(gw.expose("mcp", {
        "oauth_start": m_oauth_start, "oauth_logout": m_oauth_logout,
        "list": m_list, "save": m_save, "remove": m_remove, "set_enabled": m_set_enabled,
        "reconnect": m_reconnect, "test": m_test, "set_profile": m_set_profile,
        "session": m_session, "session_set": m_session_set,
    }))
    ctx.on("mcp/changed", lambda uid: gw.to_user(uid, {"t": "mcp"}))
