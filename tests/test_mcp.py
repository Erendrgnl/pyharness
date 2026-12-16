"""Kullanıcıya özel MCP: dosya saklama, oturum izni, görünürlük, onay, alt ajan, politika, HTTP taşıma."""
from __future__ import annotations

import asyncio
import json
import os
import re
import stat
import sys
from pathlib import Path

import httpx
import pytest
import yaml
from fake_llm import call, text
from harness.app import build
from harness.mcpclient import ServerConfig, local_name, render_result
from harness.plugins.mcp import MASK, Config

from conftest import CONFIG, POSIX_PERMS

FAKE = str(Path(__file__).resolve().parent / "fake_mcp_server.py")


def stdio(sid="fake", **extra):
    return {"id": sid, "transport": "stdio", "command": sys.executable, "args": [FAKE], **extra}


async def make_app(tmp_path, fake_llm, mcp_config=None, extra_services=None):
    data = tmp_path / "data"
    data.mkdir()
    (data / "config.yaml").write_text(CONFIG, encoding="utf-8")
    (data / "profile.yaml").write_text(yaml.safe_dump({
        "bundles": ["base"], "overrides": [{"id": "mcp", "config": mcp_config or {}}]}), encoding="utf-8")
    root, _ = await build(data, extra_services={"llm_transport": fake_llm.transport, **(extra_services or {})})
    return root, data


async def new_user(root, name="ayse"):
    return await root.services["auth"].create_user(name, "parola1234", "user")


def is_mcp(name: str) -> bool:
    return re.match(r"mcp\d+__", name) is not None


def names(root, agent):
    return {t.name for t in root.services["tools"].list(agent) if is_mcp(t.name)}


async def wait_state(root, uid, sid, want="connected", timeout=10):
    for _ in range(int(timeout / 0.05)):
        r = root.services["mcp"].runners.get((uid, sid))
        if r and r.state == want:
            return r
        await asyncio.sleep(0.05)
    raise AssertionError(f"{want} olmadı: {[(k, r.state, r.error) for k, r in root.services['mcp'].runners.items()]}")


async def wait_stopped(runner, timeout=10):
    """Bağlantının gerçekten kapandığını bekler (runners sözlüğünden düşmek kapanmış demek değildir)."""
    for _ in range(int(timeout / 0.05)):
        if runner.state == "stopped":
            return
        await asyncio.sleep(0.05)
    raise AssertionError(f"bağlantı kapanmadı: {runner.state}")


@pytest.fixture
async def env(tmp_path, fake_llm):
    root, data = await make_app(tmp_path, fake_llm)
    user = await new_user(root)
    yield root, data, user
    await root.dispose()


# ---------------------------------------------------------------- saklama
async def test_user_file_permissions_and_secret_masking(env):
    root, data, user = env
    svc = root.services["mcp"]
    await svc.save_server(user["id"], stdio(env={"TOKEN": "gizli-123"}))
    path = data / "mcp_users" / f"{user['id']}.json"
    assert json.loads(path.read_text(encoding="utf-8"))["servers"]["fake"]["env"] == {"TOKEN": "gizli-123"}
    assert not POSIX_PERMS or stat.S_IMODE(path.stat().st_mode) == 0o600
    assert not POSIX_PERMS or stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    listed = svc.list_servers(user["id"])[0]
    assert listed["env"] == {"TOKEN": MASK}
    # arayüz maskeli değeri geri gönderirse eski token korunur; yeni değer yazılırsa değişir
    await svc.save_server(user["id"], stdio(env={"TOKEN": MASK, "YENI": "x"}, description="d"))
    saved = svc.store.get(user["id"], "fake")
    assert saved.env == {"TOKEN": "gizli-123", "YENI": "x"} and saved.description == "d"


async def test_tool_visibility_requires_session_activation(env, fake_llm):
    root, _, user = env
    svc = root.services["mcp"]
    await svc.save_server(user["id"], stdio())
    agents = root.services["agents"]
    a1 = await agents.create(user["id"], mode="auto")
    a2 = await agents.create(user["id"], mode="auto")
    assert names(root, a1) == set()                       # varsayılan kapalı
    st = await svc.activate(a1, "fake", by="kullanıcı")
    assert st["state"] == "connected"
    tool_names = names(root, a1)
    assert tool_names == {f"mcp{user['id']}__fake__{n}" for n in ("echo", "add_note", "boom", "die", "env_probe")}
    assert names(root, a2) == set()                       # aynı kullanıcının diğer oturumu görmez
    assert not {t.name for t in root.services["tools"].list() if is_mcp(t.name)}  # ajansız listeleme gizli
    assert any(e["type"] == "mcp/enable" for e in a1.session.events)


async def test_other_users_cannot_see_or_call(env, fake_llm):
    root, _, ayse = env
    mehmet = await new_user(root, "mehmet")
    svc = root.services["mcp"]
    await svc.save_server(ayse["id"], stdio())
    agents = root.services["agents"]
    a = await agents.create(ayse["id"], mode="auto")
    await svc.activate(a, "fake", by="kullanıcı")
    victim_tool = f"mcp{ayse['id']}__fake__echo"
    b = await agents.create(mehmet["id"], mode="auto")
    assert names(root, b) == set()
    fake_llm.script = [call(victim_tool, text="sız"), text("bitti")]
    await b.run("dene", timeout=10)
    res = next(e for e in b.session.events if e["type"] == "tool/result")["data"]
    assert res["is_error"] and "Bilinmeyen araç" in res["content"]
    with pytest.raises(ValueError):
        await svc.activate(b, "fake", by="kullanıcı")     # mehmet'in böyle bir sunucusu yok


async def test_agent_calls_tool_and_prompt_lists_servers(env, fake_llm):
    root, _, user = env
    svc = root.services["mcp"]
    await svc.save_server(user["id"], stdio(description="deneme"))
    await svc.save_server(user["id"], stdio("kapali"))
    agent = await root.services["agents"].create(user["id"], mode="auto")
    await svc.activate(agent, "fake", by="kullanıcı")
    fake_llm.script = [call(f"mcp{user['id']}__fake__echo", text="merhaba"), text("bitti")]
    res = await agent.run("dene", timeout=10)
    assert res["status"] == "stop"
    result = next(e for e in agent.session.events if e["type"] == "tool/result")["data"]
    assert result["content"] == "echo: merhaba" and not result["is_error"]
    system = fake_llm.requests[0]["messages"][0]["content"]
    assert "# MCP sunucuları" in system and "fake: 5 araç, deneme" in system and "Sahte sunucu." in system
    assert "KAPALI MCP sunucuları: kapali" in system and "request_mcp" in system
    assert any(t["function"]["name"].endswith("__echo") for t in fake_llm.requests[0]["tools"])


async def test_read_only_mode_hint_and_deny(env, fake_llm):
    root, _, user = env
    svc = root.services["mcp"]
    await svc.save_server(user["id"], stdio())
    agent = await root.services["agents"].create(user["id"], mode="read-only")
    await svc.activate(agent, "fake", by="kullanıcı")
    p = f"mcp{user['id']}__fake__"
    fake_llm.script = [call(p + "echo", text="a"), call(p + "add_note", note="x"), call(p + "boom"), text("son")]
    await agent.run("dene", timeout=10)
    out = [e["data"] for e in agent.session.events if e["type"] == "tool/result"]
    assert out[0]["content"] == "echo: a"
    offered = {t["function"]["name"] for t in fake_llm.requests[0]["tools"]}
    assert p + "echo" in offered                                        # salt okunur ipuçlu araç görünür
    assert p + "add_note" not in offered and p + "boom" not in offered   # yazanlar salt okunur modda gizli
    assert out[1]["is_error"] and out[2]["is_error"]                     # uydurma çağrı yine çalışmaz


async def test_deactivate_stops_connection_and_hides_tools(env):
    root, _, user = env
    svc = root.services["mcp"]
    await svc.save_server(user["id"], stdio())
    a = await root.services["agents"].create(user["id"], mode="auto")
    b = await root.services["agents"].create(user["id"], mode="auto")
    await svc.activate(a, "fake", by="kullanıcı")
    await svc.activate(b, "fake", by="kullanıcı")
    await svc.deactivate(a, "fake", by="kullanıcı")
    assert names(root, a) == set() and names(root, b)      # b hâlâ kullanıyor: bağlantı açık
    await svc.deactivate(b, "fake", by="kullanıcı")
    assert not svc.runners and names(root, b) == set()


async def test_activation_survives_agent_reload_from_log(env):
    root, _, user = env
    svc = root.services["mcp"]
    await svc.save_server(user["id"], stdio())
    agents = root.services["agents"]
    a = await agents.create(user["id"], mode="auto")
    await svc.activate(a, "fake", by="kullanıcı")
    await svc.deactivate(a, "fake", by="kullanıcı")
    await svc.activate(a, "fake", by="kullanıcı")
    sid = a.id
    await svc.shutdown()
    agents.agents.pop(sid)                                  # bellekten düşür: günlükten yeniden kurulacak
    again = await agents.open(sid)
    assert again.mcp_active == {"fake"}
    await wait_state(root, user["id"], "fake")
    assert names(root, again)


async def test_reconnects_after_process_dies(env, fake_llm):
    root, _, user = env
    svc = root.services["mcp"]
    await svc.save_server(user["id"], stdio())
    agent = await root.services["agents"].create(user["id"], mode="auto")
    await svc.activate(agent, "fake", by="kullanıcı")
    fake_llm.script = [call(f"mcp{user['id']}__fake__die"), text("öldü")]
    await agent.run("öldür", timeout=10)
    assert next(e for e in agent.session.events if e["type"] == "tool/result")["data"]["is_error"]
    await asyncio.sleep(0.2)
    await wait_state(root, user["id"], "fake")
    assert names(root, agent)


async def test_remove_server_cleans_everything(env):
    root, _, user = env
    svc = root.services["mcp"]
    await svc.save_server(user["id"], stdio())
    agent = await root.services["agents"].create(user["id"], mode="auto")
    await svc.activate(agent, "fake", by="kullanıcı")
    svc.set_profile(user["id"], "inceleyici", ["fake"])
    await svc.remove_server(user["id"], "fake")
    assert not svc.runners and agent.mcp_active == set() and names(root, agent) == set()
    assert svc.store.profiles(user["id"]) == {}


# ---------------------------------------------------------------- alt ajanlar
async def test_subagent_needs_profile_listing_and_parent_access(env):
    root, _, user = env
    svc = root.services["mcp"]
    uid = user["id"]
    await svc.save_server(uid, stdio())
    await root.services["subagents"].save(uid, name="inceleyici", description="d", instructions="i", tools=None)
    await root.services["subagents"].save(uid, name="yazici", description="d", instructions="i", tools=None)
    agents = root.services["agents"]
    parent = await agents.create(uid, mode="auto")
    await svc.activate(parent, "fake", by="kullanıcı")
    svc.set_profile(uid, "inceleyici", ["fake"])
    listed = await agents.create(uid, origin="parent", parent=parent, profile="inceleyici")
    unlisted = await agents.create(uid, origin="parent", parent=parent, profile="yazici")
    plain = await agents.create(uid, origin="parent", parent=parent)
    assert names(root, parent) and names(root, listed) == names(root, parent)
    assert names(root, unlisted) == set() and names(root, plain) == set()   # varsayılan: alt ajan görmez
    await svc.deactivate(parent, "fake", by="kullanıcı")
    assert svc.agent_can_use(listed, uid, "fake") and not svc.agent_can_use(parent, uid, "fake")   # profil izni kalıcı


# ---------------------------------------------------------------- onay akışları
async def answer_next(root, user, decision, box):
    for _ in range(200):
        pending = root.services["approval"].list_for(user["id"])
        if pending:
            box.append(pending[0])
            root.services["approval"].answer(pending[0]["id"], user["id"], decision)
            return
        await asyncio.sleep(0.02)
    raise AssertionError("onay isteği gelmedi")


async def test_request_mcp_requires_user_approval(env, fake_llm):
    root, _, user = env
    svc = root.services["mcp"]
    await svc.save_server(user["id"], stdio())
    agent = await root.services["agents"].create(user["id"], origin="web", mode="ask")
    fake_llm.script = [call("request_mcp", server="fake", reason="deneme"), text("açtım")]
    box: list = []
    task = asyncio.create_task(answer_next(root, user, "allow", box))
    agent.followup("mcp aç")
    await agent.wait_idle(10)
    await task
    assert box[0]["kind"] == "mcp" and "fake" in box[0]["title"] and box[0]["detail"]["gerekçe"] == "deneme"
    assert agent.mcp_active == {"fake"} and names(root, agent)
    res = next(e for e in agent.session.events if e["type"] == "tool/result")["data"]
    assert "5 araç" in res["content"]


async def test_request_mcp_denied_and_noninteractive(env, fake_llm):
    root, _, user = env
    svc = root.services["mcp"]
    await svc.save_server(user["id"], stdio())
    agent = await root.services["agents"].create(user["id"], origin="web", mode="ask")
    fake_llm.script = [call("request_mcp", server="fake"), text("olmadı")]
    task = asyncio.create_task(answer_next(root, user, "deny", []))
    agent.followup("mcp aç")
    await agent.wait_idle(10)
    await task
    assert agent.mcp_active == set() and not svc.runners
    api = await root.services["agents"].create(user["id"], origin="api", mode="auto")
    fake_llm.script = [call("request_mcp", server="fake"), text("olmadı")]
    await api.run("aç", timeout=10)
    res = next(e for e in api.session.events if e["type"] == "tool/result")["data"]
    assert res["is_error"] and "isteyemez" in res["content"]


async def test_propose_server_saves_after_approval_without_activating(env, fake_llm):
    root, _, user = env
    agent = await root.services["agents"].create(user["id"], origin="web", mode="ask")
    fake_llm.script = [call("propose_mcp_server", id="wiki", transport="http", url="https://wiki.example.internal/mcp",
                            description="kurum wiki"), text("önerdim")]
    box: list = []
    task = asyncio.create_task(answer_next(root, user, "allow", box))
    agent.followup("wiki ekle")
    await agent.wait_idle(10)
    await task
    assert box[0]["detail"]["çalıştırılacak/adres"] == "https://wiki.example.internal/mcp"
    cfg = root.services["mcp"].store.get(user["id"], "wiki")
    assert cfg and cfg.url == "https://wiki.example.internal/mcp" and cfg.env == {} and cfg.headers == {}
    assert agent.mcp_active == set()                      # eklemek açmak değildir


# ---------------------------------------------------------------- ortam ve politika
async def test_env_filtered_and_no_dollar_expansion(env, fake_llm, monkeypatch):
    monkeypatch.setenv("HARNESS_SECRET_THING", "gizli")
    monkeypatch.setenv("MY_HOST_ONLY", "sunucu-degeri")
    root, _, user = env
    svc = root.services["mcp"]
    await svc.save_server(user["id"], stdio(env={"TOKEN": "${MY_HOST_ONLY}", "ACIK": "evet"}))
    agent = await root.services["agents"].create(user["id"], mode="auto")
    await svc.activate(agent, "fake", by="kullanıcı")
    p = f"mcp{user['id']}__fake__env_probe"
    fake_llm.script = [call(p, var="TOKEN"), call(p, var="ACIK"), call(p, var="HARNESS_SECRET_THING"), text("ok")]
    await agent.run("bak", timeout=10)
    outs = [e["data"]["content"] for e in agent.session.events if e["type"] == "tool/result"]
    assert outs == ["${MY_HOST_ONLY}", "evet", "<yok>"]   # sunucu ortamından değer okunamaz


async def test_stdio_runs_in_users_workspace(env, fake_llm):
    root, _, user = env
    svc = root.services["mcp"]
    await svc.save_server(user["id"], stdio())
    agent = await root.services["agents"].create(user["id"], mode="auto")
    await svc.activate(agent, "fake", by="kullanıcı")
    fake_llm.script = [call(f"mcp{user['id']}__fake__env_probe", var="@cwd"), text("ok")]
    await agent.run("bak", timeout=10)
    cwd = next(e for e in agent.session.events if e["type"] == "tool/result")["data"]["content"]
    assert Path(cwd).resolve() == agent.workspace.resolve()


async def test_policy_disallows_stdio_hosts_and_limits(tmp_path, fake_llm):
    root, _ = await make_app(tmp_path, fake_llm, {"allow_stdio": False, "allowed_hosts": ["*.example.internal"],
                                                   "max_servers_per_user": 2})
    try:
        user = await new_user(root)
        svc = root.services["mcp"]
        with pytest.raises(ValueError, match="stdio"):
            await svc.save_server(user["id"], stdio())
        with pytest.raises(ValueError, match="izin verilmiyor"):
            await svc.save_server(user["id"], {"id": "x", "transport": "http", "url": "https://evil.example/mcp"})
        with pytest.raises(ValueError, match="http"):
            await svc.save_server(user["id"], {"id": "x", "transport": "http", "url": "ftp://wiki.example.internal/mcp"})
        await svc.save_server(user["id"], {"id": "a", "transport": "http", "url": "https://wiki.example.internal/mcp"})
        await svc.save_server(user["id"], {"id": "b", "transport": "http", "url": "https://git.example.internal/mcp"})
        with pytest.raises(ValueError, match="en fazla 2"):
            await svc.save_server(user["id"], {"id": "c", "transport": "http", "url": "https://x.example.internal/mcp"})
        await svc.save_server(user["id"], {"id": "a", "transport": "http", "url": "https://wiki.example.internal/v2"})  # güncelleme sayılmaz
    finally:
        await root.dispose()


async def test_tools_allow_deny_and_read_only_patterns(env):
    root, _, user = env
    svc = root.services["mcp"]
    await svc.save_server(user["id"], stdio(tools_allow=["echo", "add_*", "boom"], tools_deny=["boom"],
                                            read_only_tools=["add_*"], trust_read_only_hint=False))
    agent = await root.services["agents"].create(user["id"], mode="auto")
    await svc.activate(agent, "fake", by="kullanıcı")
    tools = {t.name: t for t in root.services["tools"].list(agent) if is_mcp(t.name)}
    p = f"mcp{user['id']}__fake__"
    assert set(tools) == {p + "echo", p + "add_note"}
    assert tools[p + "add_note"].read_only and not tools[p + "echo"].read_only


async def test_connection_test_and_error_reporting(env):
    root, _, user = env
    svc = root.services["mcp"]
    await svc.save_server(user["id"], stdio())
    ok = await svc.test(user["id"], "fake")
    assert ok["ok"] and {t["name"] for t in ok["tools"]} >= {"echo", "boom"}
    await svc.save_server(user["id"], {"id": "bozuk", "transport": "stdio", "command": "/yok/boyle/bir/komut"})
    bad = await svc.test(user["id"], "bozuk")
    assert not bad["ok"] and bad["error"]


async def test_disabling_plugin_removes_tools_and_filter(env):
    root, _, user = env
    svc = root.services["mcp"]
    await svc.save_server(user["id"], stdio())
    agent = await root.services["agents"].create(user["id"], mode="auto")
    await svc.activate(agent, "fake", by="kullanıcı")
    await root.unmount("mcp")
    assert not any(is_mcp(t.name) for t in root.services["tools"].list(agent))
    assert "mcp" not in root.services


# ---------------------------------------------------------------- HTTP taşıma
def http_handler(calls: list):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "DELETE":
            calls.append(("DELETE", request.headers.get("mcp-session-id")))
            return httpx.Response(200)
        msg = json.loads(request.content)
        method, mid = msg.get("method"), msg.get("id")
        calls.append((method, request.headers.get("mcp-session-id"), request.headers.get("authorization")))
        if mid is None:
            return httpx.Response(202)
        if method == "initialize":
            body = {"jsonrpc": "2.0", "id": mid, "result": {"protocolVersion": "2025-06-18", "capabilities": {},
                                                           "serverInfo": {"name": "h"}}}
            return httpx.Response(200, json=body, headers={"mcp-session-id": "S1"})
        if method == "tools/list":
            body = {"jsonrpc": "2.0", "id": mid, "result": {"tools": [
                {"name": "ara", "description": "d", "inputSchema": {"type": "object"}, "annotations": {"readOnlyHint": True}}]}}
            return httpx.Response(200, json=body)
        if method == "tools/call":
            note = {"jsonrpc": "2.0", "method": "notifications/progress", "params": {}}
            resp = {"jsonrpc": "2.0", "id": mid, "result": {"content": [{"type": "text", "text": "sse-sonuç"}]}}
            sse = f"data: {json.dumps(note)}\n\ndata: {json.dumps(resp)}\n\n"
            return httpx.Response(200, content=sse.encode(), headers={"content-type": "text/event-stream"})
        return httpx.Response(400)
    return handler


async def test_http_transport_per_user_token_json_and_sse(tmp_path, fake_llm):
    calls: list = []
    root, _ = await make_app(tmp_path, fake_llm, None, {"mcp_http_transport": httpx.MockTransport(http_handler(calls))})
    try:
        user = await new_user(root)
        svc = root.services["mcp"]
        await svc.save_server(user["id"], {"id": "wiki", "transport": "http", "url": "http://wiki.test/mcp",
                                           "headers": {"Authorization": "Bearer kullanici-tokeni"}})
        agent = await root.services["agents"].create(user["id"], mode="read-only")
        await svc.activate(agent, "wiki", by="kullanıcı")
        fake_llm.script = [call(f"mcp{user['id']}__wiki__ara"), text("bitti")]
        await agent.run("ara", timeout=10)
        result = next(e for e in agent.session.events if e["type"] == "tool/result")["data"]
        assert result["content"] == "sse-sonuç"
        call_req = next(c for c in calls if c[0] == "tools/call")
        assert call_req[1] == "S1" and call_req[2] == "Bearer kullanici-tokeni"
    finally:
        await root.dispose()
    assert ("DELETE", "S1") in calls


# ---------------------------------------------------------------- RPC
async def test_rpc_endpoints_are_user_scoped(env):
    root, _, ayse = env
    mehmet = await new_user(root, "mehmet")
    transport = httpx.ASGITransport(app=root.services["http"].app)
    H = {"X-Harness": "1"}

    async def rpc(c, ns, method, **args):
        r = await c.post(f"/api/rpc/{ns}/{method}", headers=H, json={"args": args})
        return r.json()

    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c, \
            httpx.AsyncClient(transport=transport, base_url="http://test") as d:
        assert (await c.post("/auth/login", json={"username": "ayse", "password": "parola1234"})).status_code == 200
        assert (await d.post("/auth/login", json={"username": "mehmet", "password": "parola1234"})).status_code == 200
        me = (await rpc(c, "me", "get"))["result"]
        assert me["features"]["mcp"] is True
        saved = await rpc(c, "mcp", "save", server=stdio(env={"T": "s"}))
        assert saved["ok"] and saved["result"]["env"] == {"T": MASK}
        bad = await rpc(c, "mcp", "save", server={"id": "Kötü Ad", "command": "x"})
        assert not bad["ok"] and "geçersiz sunucu id" in bad["error"]["message"]
        assert [s["id"] for s in (await rpc(c, "mcp", "list"))["result"]["servers"]] == ["fake"]
        assert (await rpc(d, "mcp", "list"))["result"]["servers"] == []            # başkasının sunucusu görünmez
        s = (await rpc(c, "sessions", "create", mode="auto"))["result"]
        on = await rpc(c, "mcp", "session_set", session_id=s["id"], id="fake", active=True)
        assert on["ok"] and on["result"]["state"] == "connected"
        view = (await rpc(c, "mcp", "session", session_id=s["id"]))["result"]
        assert view[0]["active"] and view[0]["tools"] == 5
        other = await rpc(d, "mcp", "session", session_id=s["id"])                 # başkasının oturumu
        assert not other["ok"]
        off = await rpc(c, "mcp", "session_set", session_id=s["id"], id="fake", active=False)
        assert off["ok"] and not root.services["mcp"].runners


# ---------------------------------------------------------------- birim
def test_config_validation():
    with pytest.raises(ValueError, match="command"):
        ServerConfig(id="a", transport="stdio")
    with pytest.raises(ValueError, match="url"):
        ServerConfig(id="a", transport="http")
    with pytest.raises(ValueError, match="geçersiz sunucu id"):
        ServerConfig(id="A b", command="x")
    with pytest.raises(ValueError, match="ortam değişkeni"):
        ServerConfig(id="a", command="x", env={"1 BOZUK": "v"})
    with pytest.raises(ValueError, match="başlık"):
        ServerConfig(id="a", transport="http", url="http://x", headers={"X": "a\nb: c"})
    assert Config().allow_stdio is True and Config().max_servers_per_user == 10


def test_local_name_unique_per_owner_sanitized_and_short():
    assert local_name(3, "gh", "search.repos") == "mcp3__gh__search_repos"
    assert local_name(3, "gh", "x") != local_name(4, "gh", "x")
    long = local_name(3, "gh", "x" * 200)
    assert len(long) <= 64 and long.startswith("mcp3__gh__")
    assert local_name(3, "gh", "x" * 200) == long and local_name(3, "gh", "x" * 199 + "y") != long


def test_render_result_blocks():
    out = render_result({"content": [
        {"type": "text", "text": "a"},
        {"type": "image", "data": "AAAA", "mimeType": "image/png"},
        {"type": "resource", "resource": {"uri": "file:///x", "text": "içerik"}},
        {"type": "resource_link", "uri": "http://u"},
    ]})
    assert out.splitlines()[0] == "a" and "image/png" in out and "içerik" in out and "http://u" in out
    assert json.loads(render_result({"content": [], "structuredContent": {"k": 1}})) == {"k": 1}


# ------------------------------------------------- update_mcp_server (onaylı düzenleme)
async def test_update_mcp_server_diff_preserves_secrets_and_restarts(env, fake_llm):
    root, _, user = env
    svc, uid = root.services["mcp"], user["id"]
    await svc.save_server(uid, stdio(env={"TOKEN": "gizli-123"}, description="eski"))
    agent = await root.services["agents"].create(uid, origin="web", mode="ask")
    await svc.activate(agent, "fake", by="kullanıcı")
    first = svc.runners[(uid, "fake")]
    fake_llm.script = [call("update_mcp_server", server="fake", description="yeni", tools_deny=["boom"], reason="temizlik"),
                       text("tamam")]
    box: list = []
    task = asyncio.create_task(answer_next(root, user, "allow", box))
    agent.followup("güncelle")
    await agent.wait_idle(10)
    await task
    d = box[0]["detail"]
    assert box[0]["kind"] == "mcp" and d["açıklama"] == "eski  →  yeni" and d["hariç araçlar"] == "(boş)  →  boom"
    assert "gizli-123" not in json.dumps(box[0])                          # sır kartta yok
    cfg = svc.store.get(uid, "fake")
    assert cfg.description == "yeni" and cfg.tools_deny == ["boom"] and cfg.env == {"TOKEN": "gizli-123"}
    second = await wait_state(root, uid, "fake")
    assert second is not first                                            # ayar değişti → yeniden bağlandı
    assert not any(n.endswith("__boom") for n in names(root, agent))


async def test_update_mcp_server_denied_and_validation_errors(env, fake_llm):
    root, _, user = env
    svc, uid = root.services["mcp"], user["id"]
    await svc.save_server(uid, stdio(description="eski"))
    await svc.save_server(uid, {"id": "uzak", "transport": "http", "url": "https://mcp.ornek.com/mcp"})
    agent = await root.services["agents"].create(uid, origin="web", mode="ask")
    fake_llm.script = [call("update_mcp_server", server="fake", command="calistir-beni"), text("tamam")]
    box: list = []
    task = asyncio.create_task(answer_next(root, user, "deny", box))
    agent.followup("güncelle")
    await agent.wait_idle(10)
    await task
    assert "komut" in box[0]["detail"]                                    # komut değişikliği açıkça gösterilir
    assert svc.store.get(uid, "fake").command == sys.executable           # reddedildi: değişmedi
    agent2 = await root.services["agents"].create(uid, origin="web", mode="ask")
    fake_llm.script = [call("update_mcp_server", server="yok", description="x"),
                       call("update_mcp_server", server="uzak", command="x"),     # http'de komut olmaz
                       call("update_mcp_server", server="fake", url="http://x"),  # stdio'da adres olmaz
                       call("update_mcp_server", server="fake", description="eski"),  # değişiklik yok
                       text("tamam")]
    agent2.followup("dene")
    await agent2.wait_idle(10)
    res = [e["data"] for e in agent2.session.events if e["type"] == "tool/result"]
    assert [r["is_error"] for r in res] == [True, True, True, False] and "değişiklik yok" in res[3]["content"]


async def test_update_mcp_server_respects_policy_and_other_users(tmp_path, fake_llm):
    root, _ = await make_app(tmp_path, fake_llm, {"allowed_hosts": ["*.ornek.com"]})
    try:
        ayse, mehmet = await new_user(root), await new_user(root, "mehmet")
        svc = root.services["mcp"]
        await svc.save_server(ayse["id"], {"id": "uzak", "transport": "http", "url": "https://a.ornek.com/mcp"})
        await svc.save_server(mehmet["id"], {"id": "mm", "transport": "http", "url": "https://b.ornek.com/mcp"})
        agent = await root.services["agents"].create(ayse["id"], origin="web", mode="ask")
        fake_llm.script = [call("update_mcp_server", server="uzak", url="https://kotu.example.org/mcp"),
                           call("update_mcp_server", server="mm", description="ele geçir"), text("tamam")]
        agent.followup("dene")
        await agent.wait_idle(10)
        res = [e["data"] for e in agent.session.events if e["type"] == "tool/result"]
        assert all(r["is_error"] for r in res) and "izin verilmiyor" in res[0]["content"]
        assert svc.store.get(mehmet["id"], "mm").description == ""
    finally:
        await root.dispose()


# ------------------------------------------------- alt ajan izni ebeveynden bağımsız (zamanlanmış görev senaryosu)
async def prepare_profile(root, user, tools=None, servers=("fake",), name="uzman"):
    await root.services["subagents"].save(user["id"], name=name, description="d", instructions=f"Rolün: {name}", tools=tools)
    root.services["mcp"].set_profile(user["id"], name, list(servers))


async def test_profile_grant_needs_no_parent_activation_and_connects_lazily(tmp_path, fake_llm):
    root, _ = await make_app(tmp_path, fake_llm, {"subagent_idle_s": 0})
    try:
        user = await new_user(root)
        svc, uid = root.services["mcp"], user["id"]
        await svc.save_server(uid, stdio())
        await prepare_profile(root, user)
        await root.services["subagents"].save(uid, name="yabanci", description="d", instructions="i", tools=None)
        agents = root.services["agents"]
        parent = await agents.create(uid, origin="schedule", mode="auto")             # MCP hiç açılmamış ana oturum
        listed = await agents.create(uid, origin="parent", parent=parent, profile="uzman")
        other = await agents.create(uid, origin="parent", parent=parent, profile="yabanci")
        plain = await agents.create(uid, origin="parent", parent=parent)
        assert not svc.runners                                                         # henüz bağlantı yok (tembel)
        assert svc.agent_can_use(listed, uid, "fake") and not svc.agent_can_use(parent, uid, "fake")
        await svc.acquire_lease(listed)                                                # alt ajan ilk modele gitmeden önce
        assert svc.runners and len(names(root, listed)) == 5
        assert names(root, parent) == set() and names(root, other) == set() and names(root, plain) == set()
        runner = svc.runners[(uid, "fake")]
        svc.release_lease(listed)
        await wait_stopped(runner)
        assert not svc.runners                                                         # bırakılınca bağlantı kapandı
    finally:
        await root.dispose()


async def test_scheduled_task_subagent_calls_mcp_tool_end_to_end(tmp_path, fake_llm):
    root, _ = await make_app(tmp_path, fake_llm, {"subagent_idle_s": 0})
    try:
        user = await new_user(root)
        svc, uid = root.services["mcp"], user["id"]
        await svc.save_server(uid, stdio())
        await prepare_profile(root, user, tools=["read_file"])                          # araç izin listesi de var
        sched = await root.services["agents"].create(uid, origin="schedule", mode="auto")
        seen = {}

        def respond(body):
            sysmsg = body["messages"][0]["content"]
            if "Rolün: uzman" in sysmsg:
                seen["runner"] = svc.runners.get((uid, "fake"))
                seen["tools"] = {t["function"]["name"] for t in body["tools"]}
                seen["system"] = sysmsg
                last = body["messages"][-1]
                if last["role"] == "tool":
                    return text("sonuç: " + last["content"])
                return call(f"mcp{uid}__fake__echo", text="merhaba")
            return text("bitti")

        fake_llm.script = [respond] * 6
        res = await root.services["subagents"].spawn(sched, "mcp ile yap", profile="uzman", timeout=15)
        assert res["status"] == "stop" and res["output"] == "sonuç: echo: merhaba"
        assert seen["tools"] == {"read_file"} | {f"mcp{uid}__fake__{t}" for t in ("echo", "add_note", "boom", "die", "env_probe")}
        assert "fake: 5 araç" in seen["system"]                                         # istem bölümü sunucuyu gösterdi
        await wait_stopped(seen["runner"])
        assert not svc.runners
    finally:
        await root.dispose()


async def test_connection_is_reused_across_consecutive_subagents_then_dropped(tmp_path, fake_llm):
    root, _ = await make_app(tmp_path, fake_llm, {"subagent_idle_s": 0.4})
    try:
        user = await new_user(root)
        svc, uid = root.services["mcp"], user["id"]
        await svc.save_server(uid, stdio())
        await prepare_profile(root, user)
        parent = await root.services["agents"].create(uid, origin="schedule", mode="auto")
        fake_llm.script = [text("a"), text("b")]
        await root.services["subagents"].spawn(parent, "bir", profile="uzman", timeout=15)
        first = svc.runners[(uid, "fake")]
        await root.services["subagents"].spawn(parent, "iki", profile="uzman", timeout=15)
        assert svc.runners[(uid, "fake")] is first                                      # yeniden bağlanılmadı
        await wait_stopped(first)
        assert not svc.runners                                                          # boşta kalınca bırakıldı
    finally:
        await root.dispose()


async def test_profile_root_session_gets_profile_servers(env):
    root, _, user = env
    svc, uid = root.services["mcp"], user["id"]
    await svc.save_server(uid, stdio())
    await prepare_profile(root, user)
    a = await root.services["agents"].create(uid, origin="schedule", mode="auto", profile="uzman")
    assert a.parent is None and not a.mcp_active
    await svc.acquire_lease(a)
    assert len(names(root, a)) == 5


async def test_disabled_server_or_other_user_gets_nothing_via_profile(env):
    root, _, user = env
    mehmet = await new_user(root, "mehmet")
    svc, uid = root.services["mcp"], user["id"]
    await svc.save_server(uid, stdio())
    await prepare_profile(root, user)
    await prepare_profile(root, mehmet, servers=())                                     # aynı adlı ama kendi, boş profil
    agents = root.services["agents"]
    a = await agents.create(uid, origin="schedule", mode="auto", profile="uzman")
    m = await agents.create(mehmet["id"], origin="schedule", mode="auto", profile="uzman")
    assert svc.agent_can_use(a, uid, "fake")
    assert not svc.agent_can_use(m, uid, "fake") and not svc.agent_can_use(m, mehmet["id"], "fake")
    await svc.set_enabled(uid, "fake", False)                                           # tanımda kapalı: profil de işlemez
    assert not svc.agent_can_use(a, uid, "fake")
    await svc.acquire_lease(a)
    assert not svc.runners and names(root, a) == set()


async def test_allowlist_still_blocks_other_builtin_tools_for_profile_agent(env):
    root, _, user = env
    svc, uid = root.services["mcp"], user["id"]
    await svc.save_server(uid, stdio())
    await prepare_profile(root, user, tools=["read_file"])
    parent = await root.services["agents"].create(uid, origin="schedule", mode="auto")
    child = await root.services["agents"].create(uid, origin="parent", parent=parent, profile="uzman")
    await svc.acquire_lease(child)
    got = {t.name for t in root.services["tools"].list(child)}
    assert "read_file" in got and "bash" not in got and "write_file" not in got        # izin listesi yerleşik araçlarda geçerli
    assert len([n for n in got if is_mcp(n)]) == 5
