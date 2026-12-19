"""Claude Code sağlayıcısı: adaptör, izin eşlemesi, oturum sürekliliği ve onay köprüsü (sahte `claude` ile)."""
from __future__ import annotations

import asyncio
import json
import stat
import sys
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
import pytest_asyncio

from conftest import CONFIG
from harness.app import build
from harness.plugins import claudecode as cc
from harness.plugins.llm import LLMError
from harness.settings import ProviderSettings

FAKE = Path(__file__).parent / "fake_claude.py"


@pytest.fixture
def claude_bin(tmp_path, monkeypatch):
    if sys.platform == "win32":                       # Windows'ta shebang yok: npm'in kurduğu gibi bir .cmd sarmalayıcı
        exe = tmp_path / "claude.cmd"
        exe.write_text(f'@"{sys.executable}" "{FAKE}" %*\r\n', encoding="utf-8")
    else:
        exe = tmp_path / "claude"
        exe.write_text(f"#!{sys.executable}\n" + FAKE.read_text(encoding="utf-8"), encoding="utf-8")
        exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    log = tmp_path / "calls.jsonl"
    monkeypatch.setenv("FAKE_CLAUDE_LOG", str(log))
    monkeypatch.delenv("FAKE_CLAUDE_MODE", raising=False)

    def calls() -> list[dict]:
        return [json.loads(x) for x in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []

    return SimpleNamespace(path=str(exe), calls=calls)


def adapter(claude_bin, **kw) -> cc.ClaudeCodeAdapter:
    return cc.ClaudeCodeAdapter(ProviderSettings(id="claudecode", api="claudecode", cli_command=claude_bin.path,
                                                 models=["sonnet"], **kw))


def fake_agent(tmp_path, mode="ask", interactive=True, sid="abc123"):
    return SimpleNamespace(id=sid, mode=mode, interactive=interactive, workspace=tmp_path, session_allowed=set(),
                           ctx=SimpleNamespace(settings=SimpleNamespace(server=SimpleNamespace(port=8700))))


def body(*msgs, **kw):
    return {"model": "sonnet", "messages": list(msgs), **kw}


U = lambda t: {"role": "user", "content": t}          # noqa: E731
A = lambda t: {"role": "assistant", "content": t}     # noqa: E731


async def test_stream_events_become_chunks_and_result(tmp_path, claude_bin):
    chunks: list[dict] = []
    res = await adapter(claude_bin).stream(body({"role": "system", "content": "x"}, U("selam")), lambda c: chunks.append(c),
                                          fake_agent(tmp_path, "ask"))
    call = claude_bin.calls()[0]
    assert call["prompt"] == "selam" and call["cwd"] == str(tmp_path.resolve()) or call["cwd"].endswith(tmp_path.name)
    assert res.content == "Merhaba dünya" and res.finish_reason == "stop" and res.model == "claude-sonnet-5-5"
    assert "önce bakayım." in res.reasoning and "▸ Bash: ls -la" in res.reasoning and "↳ hata: izin yok" in res.reasoning
    text = "".join(c["text"] for c in chunks if c["type"] == "text")
    assert text == "Merhaba \n\ndünya\n\n"                      # kısmi akış varken assistant olayından tekrar yazılmaz
    assert res.usage["prompt_tokens"] == 100 and res.usage["completion_tokens"] == 7 and res.usage["cost_usd"] == 0.0123


@pytest.mark.parametrize("mode, kw, expect, absent", [
    ("read-only", {}, ["dontAsk", cc.READ_ONLY_TOOLS], ["--permission-prompt-tool"]),
    ("ask", {}, ["manual", "--permission-prompt-tool", cc.APPROVE_TOOL, "--mcp-config"], ["bypassPermissions"]),
    ("auto", {}, ["acceptEdits", "--permission-prompt-tool"], ["bypassPermissions"]),
    ("auto", {"allow_bypass": True}, ["bypassPermissions"], ["--permission-prompt-tool", "--mcp-config"]),
    ("auto", {"allow_bypass": True, "restricted": True}, ["--restricted", "acceptEdits"], ["bypassPermissions"]),
])
async def test_permission_mode_mapping(tmp_path, claude_bin, mode, kw, expect, absent):
    await adapter(claude_bin, **kw).stream(body(U("x"), reasoning_effort="high"), None, fake_agent(tmp_path, mode))
    args = claude_bin.calls()[0]["args"]
    for e in expect:
        assert e in args, (e, args)
    for a in absent:
        assert a not in args, (a, args)
    assert args[args.index("--model") + 1] == "sonnet" and args[args.index("--effort") + 1] == "high"
    cfg = json.loads(args[args.index("--mcp-config") + 1]) if "--mcp-config" in args else None
    if cfg:
        assert cfg["mcpServers"]["harness"]["url"].startswith("http://127.0.0.1:8700/mcp/claudecode/")


async def test_effort_none_and_default_model_omit_flags(tmp_path, claude_bin):
    await adapter(claude_bin).stream({"model": "default", "reasoning_effort": "none", "messages": [U("x")]}, None, fake_agent(tmp_path))
    args = claude_bin.calls()[0]["args"]
    assert "--effort" not in args and "--model" not in args


async def test_session_continuity_and_fallback(tmp_path, claude_bin, monkeypatch):
    ad, agent = adapter(claude_bin), fake_agent(tmp_path, sid="s-one")
    sid = cc.claude_session_id("s-one")
    await ad.stream(body(U("bir")), None, agent)
    await ad.stream(body(U("bir"), A("cevap"), U("iki")), None, agent)
    first, second = claude_bin.calls()
    assert first["args"][first["args"].index("--session-id") + 1] == sid and "--resume" not in first["args"]
    assert second["args"][second["args"].index("--resume") + 1] == sid and second["prompt"] == "iki"
    # oturum Claude tarafında yoksa (--resume başarısız) --session-id ile yeniden denenir
    monkeypatch.setenv("FAKE_CLAUDE_MODE", "resume_missing")
    res = await ad.stream(body(U("bir"), A("cevap"), U("üç")), None, agent)
    tail = claude_bin.calls()[2:]
    assert "--resume" in tail[0]["args"] and "--session-id" in tail[1]["args"] and res.content == "Merhaba dünya"


async def test_queued_user_messages_are_joined_and_plain_call_has_no_tools(tmp_path, claude_bin):
    ad = adapter(claude_bin)
    await ad.stream(body(U("a"), A("x"), U("b"), U("c")), None, fake_agent(tmp_path))
    assert claude_bin.calls()[0]["prompt"] == "b\n\nc"
    await ad.stream(body(U("özetle")), None, None)               # ajan yok: araçsız, oturumsuz
    args = claude_bin.calls()[1]["args"]
    assert "--no-session-persistence" in args and args[args.index("--tools") + 1] == ""


async def test_profile_instructions_and_env_note_reach_claude(tmp_path, claude_bin, monkeypatch):
    seen: list[str] = []
    real_run = cc.ClaudeCodeAdapter._run_once

    async def spy(self, body_, prompt, agent, session_flag, token, push, system_file=None):
        seen.append(Path(system_file).read_text(encoding="utf-8"))           # dosya tur bitince silinir
        return await real_run(self, body_, prompt, agent, session_flag, token, push, system_file)

    monkeypatch.setattr(cc.ClaudeCodeAdapter, "_run_once", spy)
    agent = fake_agent(tmp_path)
    agent.profile = {"name": "selamlayici", "instructions": "Her yanıtı 'MERHABA' ile başlat.\nİkinci \"satır\" %PATH%"}
    await adapter(claude_bin).stream(body({"role": "system", "content": "harness prompt"}, U("selam")), None, agent)
    args = claude_bin.calls()[0]["args"]
    path = args[args.index("--append-system-prompt-file") + 1]
    assert "--system-prompt-file" not in args and not Path(path).exists()
    assert "# Rolün: selamlayici\nHer yanıtı 'MERHABA' ile başlat.\nİkinci \"satır\" %PATH%" in seen[0]
    assert "PyHarness" in seen[0] and "present_file" in seen[0] and "harness prompt" not in seen[0]

    await adapter(claude_bin).stream(body(U("x")), None, fake_agent(tmp_path, sid="noprof"))   # profilsiz: yalnızca not
    assert seen[1] == cc.ENV_NOTE

    await adapter(claude_bin).stream(body({"role": "system", "content": "Özetle."}, U("metin")), None, None)
    args = claude_bin.calls()[2]["args"]
    assert "--system-prompt-file" in args and "--append-system-prompt-file" not in args and seen[2] == "Özetle."


async def test_errors_are_reported(tmp_path, claude_bin, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_MODE", "crash")
    with pytest.raises(LLMError, match="boom: auth failed"):
        await adapter(claude_bin).stream(body(U("x")), None, fake_agent(tmp_path))
    missing = cc.ClaudeCodeAdapter(ProviderSettings(id="c", api="claudecode", cli_command="/yok/claude"))
    with pytest.raises(LLMError, match="bulunamadı"):
        await missing.stream(body(U("x")), None, fake_agent(tmp_path))


async def test_api_key_goes_to_env(tmp_path, claude_bin):
    await adapter(claude_bin, api_key="sk-test").stream(body(U("x")), None, fake_agent(tmp_path))
    assert claude_bin.calls()[0]["key"] == "sk-test"


# ------------------------------------------------------------------ tam uygulama + onay köprüsü
@pytest_asyncio.fixture
async def cc_app(tmp_path, claude_bin):
    data = tmp_path / "data"
    data.mkdir()
    extra = (f"    - id: claudecode\n      api: claudecode\n      cli_command: {claude_bin.path}\n"
             "      models: [sonnet, opus]\n")
    (data / "config.yaml").write_text(CONFIG.replace("  default: fake/m1", extra + "  default: fake/m1"), encoding="utf-8")
    root, _ = await build(data)
    yield root
    await root.dispose()


async def test_agent_turn_with_claudecode_model(cc_app, claude_bin):
    root = cc_app
    user = await root.services["auth"].create_user("ayse", "parola1234", "admin")
    agent = await root.services["agents"].create(user["id"], origin="web", mode="auto", model="claudecode/sonnet")
    await root.services["sessions"].update(agent.session, effort="high")
    res = await agent.run("merhaba", timeout=20)
    assert res["status"] == "stop" and res["output"] == "Merhaba dünya"
    args = claude_bin.calls()[0]["args"]
    assert args[args.index("--effort") + 1] == "high" and args[args.index("--model") + 1] == "sonnet"
    ev = agent.session.last("assistant/message")["data"]
    assert ev["model"] == "claude-sonnet-5-5" and ev["usage"]["cost_usd"] == 0.0123 and not ev["tool_calls"]
    skills = root.services["skills"].store
    assert skills.get(user["id"], "claude-code") is not None          # kullanım skill'i otomatik eklendi


async def rpc(client, token, method, params=None, rid=1):
    r = await client.post(f"/mcp/claudecode/{token}", json={"jsonrpc": "2.0", "id": rid, "method": method, "params": params or {}})
    return r


async def test_bridge_asks_user_and_returns_verdict(cc_app):
    root = cc_app
    user = await root.services["auth"].create_user("ayse", "parola1234", "admin")
    agent = await root.services["agents"].create(user["id"], origin="web", mode="ask", model="claudecode/sonnet")
    cc._RUNS["tok"] = agent
    approval = root.services["approval"]
    transport = httpx.ASGITransport(app=root.services["http"].app)
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as c:
        init = (await rpc(c, "tok", "initialize", {"protocolVersion": "2025-03-26"})).json()["result"]
        assert init["capabilities"] == {"tools": {}}
        assert (await c.post("/mcp/claudecode/tok", json={"jsonrpc": "2.0", "method": "notifications/initialized"})).status_code == 202
        tools = (await rpc(c, "tok", "tools/list")).json()["result"]["tools"]
        assert [t["name"] for t in tools] == ["approve"]

        async def call(decision: str):
            t = asyncio.create_task(rpc(c, "tok", "tools/call", {"name": "approve", "arguments": {
                "tool_name": "Bash", "input": {"command": "rm -rf x"}, "tool_use_id": "tu1"}}))
            for _ in range(100):
                await asyncio.sleep(0.02)
                if approval.pending:
                    break
            (entry,) = approval.pending.values()
            assert entry["title"] == "Claude Code: Bash" and entry["detail"] == {"command": "rm -rf x"}
            assert approval.answer(entry["id"], user["id"], decision)
            return json.loads((await t).json()["result"]["content"][0]["text"])

        assert (await call("deny"))["behavior"] == "deny"
        v = await call("allow_session")
        assert v == {"behavior": "allow", "updatedInput": {"command": "rm -rf x"}}
        # "bu oturumda hep": artık sormadan izin verir
        again = await rpc(c, "tok", "tools/call", {"name": "approve", "arguments": {"tool_name": "Bash", "input": {}}})
        assert json.loads(again.json()["result"]["content"][0]["text"])["behavior"] == "allow" and not approval.pending
        assert (await c.post("/mcp/claudecode/yanlis", json={})).status_code == 404
    cc._RUNS.pop("tok", None)


async def test_bridge_denies_noninteractive_and_read_only(cc_app):
    root = cc_app
    user = await root.services["auth"].create_user("ayse", "parola1234", "admin")
    api_agent = await root.services["agents"].create(user["id"], origin="api", mode="ask", model="claudecode/sonnet")
    v = await cc.decide_permission(api_agent, "Edit", {}, None)
    assert v["behavior"] == "deny" and "allow_bypass" in v["message"] and "kaynak: API" in v["message"]
    # proje görevi: ret mesajı kaynağı ve projeye özgü çözümü söyler
    orch = await root.services["agents"].create(user["id"], origin="project", mode="auto", model="claudecode/sonnet")
    child = await root.services["agents"].create(user["id"], origin="subagent", parent=orch, model="claudecode/sonnet")
    msg = (await cc.decide_permission(child, "Bash", {}, None))["message"]
    assert "kaynak: alt ajan, kök oturum: proje" in msg and "'ask' modunda" in msg
    ro =await root.services["agents"].create(user["id"], origin="web", mode="read-only", model="claudecode/sonnet")
    assert (await cc.decide_permission(ro, "Edit", {}, None))["behavior"] == "deny"


async def test_auto_project_with_claudecode_without_bypass_is_blocked(cc_app):
    root = cc_app
    user = await root.services["auth"].create_user("ayse", "parola1234", "admin")
    svc = root.services["projects"]
    assert "allow_bypass" in svc.approval_gap("auto", "claudecode/opus")
    assert svc.approval_gap("ask", "claudecode/opus") is None and svc.approval_gap("auto", "fake/m1") is None
    p = await svc.create(user["id"], name_="P", prompt="x", model="claudecode/opus", mode="auto", max_parallel=1, agents=None)
    with pytest.raises(ValueError, match="orkestratör modeli.*allow_bypass"):
        await svc.start(user["id"], p["id"])
    assert (await svc.row(user["id"], p["id"]))["status"] == "draft"
    # beyaz listedeki ajanın modeli de denetlenir
    await root.services["subagents"].save(user["id"], name="cc", description="d", instructions="i", model="claudecode/opus")
    with pytest.raises(ValueError, match="'cc' ajanının modeli"):
        svc.check_runnable(user["id"], "auto", "fake/m1", ["cc"])
    svc.check_runnable(user["id"], "ask", "claudecode/opus", ["cc"])     # ask modunda onay kartı çıkar: engel yok
