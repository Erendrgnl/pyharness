"""MCP OAuth (yetkilendirme kodu + PKCE + dinamik kayıt + yenileme) ve HTTP geri dönüş rotası."""
from __future__ import annotations

import base64
import hashlib
import json
import re
import stat
import time
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from conftest import POSIX_PERMS
from test_mcp import make_app, new_user, wait_state

MCP = "https://mcp.test/mcp"
ORIGIN = "http://localhost:8700"


class FakeProvider:
    """Hem MCP sunucusu hem yetkilendirme sunucusu gibi davranan httpx taşıması."""

    def __init__(self) -> None:
        self.valid = {"AT1"}
        self.registered: list[dict] = []
        self.token_forms: list[dict] = []
        self.codes: dict[str, dict] = {}
        self.refresh_ok = True
        self.ttl = 3600
        self.n = 1
        self.tool_count = 1

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path, host = request.url.path, request.url.host
        if path == "/.well-known/oauth-protected-resource/mcp":
            return httpx.Response(200, json={"resource": MCP, "authorization_servers": ["https://auth.test"]})
        if path == "/.well-known/oauth-authorization-server":
            return httpx.Response(200, json={
                "issuer": "https://auth.test", "authorization_endpoint": "https://auth.test/authorize",
                "token_endpoint": "https://auth.test/token", "registration_endpoint": "https://auth.test/register",
                "code_challenge_methods_supported": ["S256"]})
        if host == "auth.test" and path == "/register":
            body = json.loads(request.content)
            self.registered.append(body)
            return httpx.Response(201, json={"client_id": "cid-1"})
        if host == "auth.test" and path == "/token":
            form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
            self.token_forms.append(form)
            if form["grant_type"] == "authorization_code":
                info = self.codes.get(form["code"])
                digest = base64.urlsafe_b64encode(hashlib.sha256(form["code_verifier"].encode()).digest()).rstrip(b"=").decode()
                if not info or info["challenge"] != digest or form["redirect_uri"] != info["redirect_uri"]:
                    return httpx.Response(400, json={"error": "invalid_grant"})
            else:
                if not self.refresh_ok or form["refresh_token"] != "RT1":
                    return httpx.Response(400, json={"error": "invalid_grant", "error_description": "yenileme reddedildi"})
            self.n += 1
            at = f"AT{self.n}"
            self.valid.add(at)
            return httpx.Response(200, json={"access_token": at, "refresh_token": "RT1", "expires_in": self.ttl,
                                             "token_type": "Bearer"})
        if host == "mcp.test" and path == "/mcp":
            if request.headers.get("authorization", "").removeprefix("Bearer ") not in self.valid:
                return httpx.Response(401, headers={"www-authenticate": 'Bearer resource_metadata="https://mcp.test/.well-known/oauth-protected-resource/mcp"'})
            msg = json.loads(request.content)
            mid = msg.get("id")
            if mid is None:
                return httpx.Response(202)
            if msg["method"] == "initialize":
                res = {"protocolVersion": "2025-06-18", "capabilities": {}, "serverInfo": {"name": "hf"}}
            elif msg["method"] == "tools/list":
                names = ["generate"] if self.tool_count == 1 else [f"{k}_{i}" for i in range(self.tool_count // 3)
                                                                   for k in ("image", "video", "audio")]
                res = {"tools": [{"name": n, "description": f"{n} üretir", "inputSchema": {"type": "object"}} for n in names]}
            else:
                res = {"content": [{"type": "text", "text": "tamam"}]}
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": mid, "result": res})
        return httpx.Response(404)

    def authorize(self, url: str) -> tuple[str, str]:
        """Tarayıcıdaki onayı taklit eder: kod üretir, (state, code) döner."""
        q = {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}
        assert q["response_type"] == "code" and q["code_challenge_method"] == "S256" and q["client_id"] == "cid-1"
        assert q["resource"] == MCP and q["redirect_uri"] == f"{ORIGIN}/oauth/mcp/callback"
        code = f"code{len(self.codes)}"
        self.codes[code] = {"challenge": q["code_challenge"], "redirect_uri": q["redirect_uri"]}
        return q["state"], code


@pytest.fixture
async def env(tmp_path, fake_llm):
    prov = FakeProvider()
    root, data = await make_app(tmp_path, fake_llm, None, {"mcp_http_transport": httpx.MockTransport(prov)})
    user = await new_user(root)
    svc = root.services["mcp"]
    await svc.save_server(user["id"], {"id": "hf", "transport": "http", "url": MCP})
    agent = await root.services["agents"].create(user["id"], mode="read-only")
    yield root, data, user, svc, prov, agent
    await root.dispose()


async def login(svc, uid, prov):
    url = (await svc.oauth_start(uid, "hf", ORIGIN))["url"]
    state, code = prov.authorize(url)
    return await svc.oauth_callback(state, code)


async def test_full_flow_login_then_connect(env):
    root, data, user, svc, prov, agent = env
    uid = user["id"]
    prov.valid.clear()                                       # henüz belirteç yok
    await svc.activate(agent, "hf", by="kullanıcı")
    runner = await wait_state(root, uid, "hf", "auth")
    assert "giriş gerekli" in runner.error
    assert svc.list_servers(uid)[0]["oauth"] == {"logged_in": False}

    ok, msg = await login(svc, uid, prov)
    assert ok, msg
    assert prov.registered[0]["token_endpoint_auth_method"] == "none"
    assert prov.registered[0]["redirect_uris"] == [f"{ORIGIN}/oauth/mcp/callback"]
    await wait_state(root, uid, "hf", "connected")
    assert svc.list_servers(uid)[0]["oauth"] == {"logged_in": True}
    assert any(t.endswith("__hf__generate") for t in svc.runners[(uid, "hf")].tool_names)

    # belirteç yalnızca kullanıcı dosyasında (0600); arayüze giden tanımda yok
    f = data / "mcp_users" / f"{uid}.json"
    assert not POSIX_PERMS or stat.S_IMODE(f.stat().st_mode) == 0o600
    assert json.loads(f.read_text(encoding="utf-8"))["oauth"]["hf"]["tokens"]["access_token"] == "AT2"
    assert "AT2" not in json.dumps(svc.list_servers(uid))


async def test_state_is_single_use_and_unknown_state_rejected(env):
    _, _, user, svc, prov, _ = env
    uid = user["id"]
    url = (await svc.oauth_start(uid, "hf", ORIGIN))["url"]
    state, code = prov.authorize(url)
    assert (await svc.oauth_callback("uydurma", code))[0] is False
    assert (await svc.oauth_callback(state, code))[0] is True
    again = await svc.oauth_callback(state, code)                     # aynı state ikinci kez
    assert again[0] is False and "süresi dolmuş" in again[1]


async def test_user_denied_and_expired_state(env):
    _, _, user, svc, prov, _ = env
    uid = user["id"]
    url = (await svc.oauth_start(uid, "hf", ORIGIN))["url"]
    state, _ = prov.authorize(url)
    ok, msg = await svc.oauth_callback(state, "", "access_denied")
    assert not ok and "access_denied" in msg
    state2, code2 = prov.authorize((await svc.oauth_start(uid, "hf", ORIGIN))["url"])
    svc._oauth_pending[state2].created -= 10_000
    assert (await svc.oauth_callback(state2, code2))[0] is False


async def test_expired_token_is_refreshed_before_request(env):
    root, _, user, svc, prov, agent = env
    uid = user["id"]
    prov.ttl = 1                                                      # AT2 hemen "eskimiş" sayılır (skew)
    assert (await login(svc, uid, prov))[0]
    rec = svc.store.oauth(uid, "hf")
    rec["tokens"]["expires_at"] = time.time() - 5
    svc.store.set_oauth(uid, "hf", rec)
    prov.ttl = 3600
    await svc.activate(agent, "hf", by="kullanıcı")
    await wait_state(root, uid, "hf", "connected")
    assert any(f["grant_type"] == "refresh_token" for f in prov.token_forms)
    assert svc.store.oauth(uid, "hf")["tokens"]["access_token"] != "AT2"


async def test_401_midsession_refreshes_and_retries(env):
    root, _, user, svc, prov, agent = env
    uid = user["id"]
    assert (await login(svc, uid, prov))[0]
    await svc.activate(agent, "hf", by="kullanıcı")
    runner = await wait_state(root, uid, "hf", "connected")
    prov.valid.clear()                                                # sunucu belirteci geçersiz kıldı
    prov.valid.add("AT-yeni")
    prov.n = 99
    prov.valid.add("AT100")                                           # yenileme AT100 üretecek
    res = await runner.client.call_tool("generate", {}, 5)
    assert res["content"][0]["text"] == "tamam"
    assert svc.store.oauth(uid, "hf")["tokens"]["access_token"] == "AT100"


async def test_refresh_rejected_goes_back_to_auth_state(env):
    root, _, user, svc, prov, agent = env
    uid = user["id"]
    assert (await login(svc, uid, prov))[0]
    await svc.activate(agent, "hf", by="kullanıcı")
    runner = await wait_state(root, uid, "hf", "connected")
    prov.refresh_ok = False
    prov.valid.clear()
    with pytest.raises(Exception, match="giriş gerekli"):
        await runner.client.call_tool("generate", {}, 5)
    await wait_state(root, uid, "hf", "auth")
    assert svc.list_servers(uid)[0]["oauth"] == {"logged_in": False}  # geçersiz refresh_token silindi


async def test_logout_clears_tokens_and_url_change_resets_login(env):
    _, _, user, svc, prov, _ = env
    uid = user["id"]
    assert (await login(svc, uid, prov))[0]
    await svc.oauth_logout(uid, "hf")
    assert svc.store.oauth(uid, "hf") is None
    assert (await login(svc, uid, prov))[0]
    await svc.save_server(uid, {"id": "hf", "transport": "http", "url": "https://mcp.test/baska"})
    assert svc.store.oauth(uid, "hf") is None


async def test_static_authorization_header_disables_oauth(env):
    root, _, user, svc, prov, agent = env
    uid = user["id"]
    prov.valid.add("STATIK")
    await svc.save_server(uid, {"id": "hf", "transport": "http", "url": MCP, "headers": {"Authorization": "Bearer STATIK"}})
    await svc.activate(agent, "hf", by="kullanıcı")
    await wait_state(root, uid, "hf", "connected")
    assert not prov.registered and not prov.token_forms


async def test_rejects_plain_http_discovery_and_bad_origin(env):
    _, _, user, svc, prov, _ = env
    with pytest.raises(ValueError, match="geçersiz adres"):
        await svc.oauth_start(user["id"], "hf", "javascript:alert(1)")
    with pytest.raises(ValueError, match="sunucu yok"):
        await svc.oauth_start(user["id"], "yok", ORIGIN)


async def test_callback_route_needs_no_cookie_and_escapes_output(env):
    root, _, user, svc, prov, _ = env
    transport = httpx.ASGITransport(app=root.services["http"].app)
    async with httpx.AsyncClient(transport=transport, base_url=ORIGIN) as c:      # çerezsiz: çapraz site dönüşü
        state, code = prov.authorize((await svc.oauth_start(user["id"], "hf", ORIGIN))["url"])
        r = await c.get("/oauth/mcp/callback", params={"state": state, "code": code})
        assert r.status_code == 200 and "Bağlandı" in r.text
        assert "default-src 'none'" in r.headers["content-security-policy"]
        bad = await c.get("/oauth/mcp/callback", params={"state": "x", "error": "<script>alert(1)</script>"})
        assert bad.status_code == 400 and "<script>" not in bad.text
    assert svc.list_servers(user["id"])[0]["oauth"]["logged_in"] is True


async def test_tool_schemas_are_capped_keeping_builtin_tools(env, monkeypatch):
    from harness.plugins import tools as tools_mod
    root, _, user, svc, prov, agent = env
    uid = user["id"]
    assert (await login(svc, uid, prov))[0]
    agent = await root.services["agents"].create(uid, mode="auto")      # yazan MCP aracı read-only kipte görünmez
    await svc.activate(agent, "hf", by="kullanıcı")
    await wait_state(root, uid, "hf", "connected")
    reg = root.services["tools"]
    listed = reg.list(agent)
    builtin = {t.name for t in listed if getattr(t, "mcp_server", None) is None}
    assert len(listed) > len(builtin)
    monkeypatch.setattr(tools_mod, "MAX_TOOLS", len(listed) - 1)
    names = {s["function"]["name"] for s in reg.schemas(agent)}
    assert len(names) == len(listed) - 1 and builtin <= names          # yerleşik araçlar kesilmez


async def test_many_mcp_tools_are_deferred_then_searched_and_loaded(env):
    root, _, user, svc, prov, _ = env
    uid = user["id"]
    prov.tool_count = 300
    assert (await login(svc, uid, prov))[0]
    agent = await root.services["agents"].create(uid, mode="auto")
    await svc.activate(agent, "hf", by="kullanıcı")
    await wait_state(root, uid, "hf", "connected")
    reg = root.services["tools"]

    names = lambda: {s["function"]["name"] for s in reg.schemas(agent)}
    first = names()
    assert not any(re.match(r"mcp\d+__", n) for n in first)               # şemalar gönderilmiyor
    assert {"tool_search", "tool_load"} <= first and len(first) < 40
    assert len(reg.deferred(agent)) == 300

    from harness.plugins.tools import ToolExecution
    def ex(name):
        return ToolExecution(agent=agent, call_id="c", name=name, raw_arguments="{}")

    found = await reg.get("tool_search").execute(ex("tool_search"), reg.get("tool_search").parameters(query="video 7"))
    assert "hf__video_7" in found and "video_7 üretir" in found
    full = f"mcp{uid}__hf__video_7"
    blocked = await reg.execute(agent, {"id": "c", "name": full, "arguments": "{}"})
    assert blocked.is_error and "tool_load" in blocked.content            # yüklenmeden çağrılamaz

    out = await reg.get("tool_load").execute(ex("tool_load"), reg.get("tool_load").parameters(names=["video_7", "yok_arac"]))
    assert "Yüklendi: video_7" in out and "yok_arac: bulunamadı" in out
    assert full in names() and len(reg.deferred(agent)) == 299
    ok = await reg.execute(agent, {"id": "c", "name": full, "arguments": "{}"})
    assert not ok.is_error and ok.content == "tamam"

    text = root.services["system_prompt"].assemble(agent)
    assert "Ertelenmiş MCP araçları" in text and "hf: " in text
    assert not re.search(r"\bvideo_7\b", text.split("Ertelenmiş MCP araçları")[1])        # yüklenen artık listede değil
    assert "audio_8" in text
