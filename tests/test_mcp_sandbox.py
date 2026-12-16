"""MCP stdio sunucuları da yol sınırına tabidir: yalnızca çalışma dizini + sunucuya tanımlı klasörler, ağ anahtarı."""
from __future__ import annotations

import asyncio
import json
import shutil
import sys
from pathlib import Path

import pytest
import yaml
from harness.app import build
from harness.mcpclient import ServerConfig, render_result

from conftest import CONFIG

FILES = str(Path(__file__).resolve().parent / "fake_mcp_files.py")
HAS_SEATBELT = sys.platform == "darwin" and shutil.which("sandbox-exec") is not None
needs_seatbelt = pytest.mark.skipif(not HAS_SEATBELT, reason="sandbox-exec (macOS) gerekli")


async def make_app(tmp_path, fake_llm, sandbox=None, mcp=None):
    data = tmp_path / "data"
    data.mkdir(parents=True)
    cfg = yaml.safe_load(CONFIG)
    if sandbox is not None:
        cfg["sandbox"] = sandbox
    (data / "config.yaml").write_text(yaml.safe_dump(cfg), encoding="utf-8")
    (data / "profile.yaml").write_text(yaml.safe_dump({"bundles": ["base"], "overrides": [{"id": "mcp", "config": mcp or {}}]}), encoding="utf-8")
    root, _ = await build(data, extra_services={"llm_transport": fake_llm.transport})
    user = await root.services["auth"].create_user("ayse", "parola1234", "user")
    return root, user, data


def server(paths=(), sid="dosya", **extra):
    # sunucu python'u başlatabilsin: venv (pyvenv.cfg) ve betiğin klasörü okunabilir olmalı
    base = [{"path": str(Path(FILES).parent), "write": False}, {"path": sys.prefix, "write": False}]
    return {"id": sid, "transport": "stdio", "command": sys.executable, "args": [FILES],
            "paths": base + [{"path": str(p), "write": w} for p, w in paths], **extra}


async def connect(root, user, cfg):
    svc = root.services["mcp"]
    await svc.save_server(user["id"], cfg)
    agent = await root.services["agents"].create(user["id"], mode="auto")
    await svc.activate(agent, cfg["id"], by="test")
    return svc.runners[(user["id"], cfg["id"])]


async def tool(runner, name, **args):
    return render_result(await runner.client.call_tool(name, args, 15))


@pytest.fixture
def tree(tmp_path):
    (tmp_path / "izinli" / "alt").mkdir(parents=True)
    (tmp_path / "izinli" / "alt" / "ok.txt").write_text("izinli-icerik", encoding="utf-8")
    (tmp_path / "yazilabilir").mkdir()
    (tmp_path / "baska").mkdir()
    (tmp_path / "baska" / "gizli.txt").write_text("GIZLI-ICERIK", encoding="utf-8")
    return tmp_path


# ---------------------------------------------------------------- tanım ve politika
async def test_server_paths_are_validated_and_normalized(tmp_path, fake_llm, tree):
    root, user, data = await make_app(tmp_path / "a", fake_llm)
    try:
        svc, uid = root.services["mcp"], user["id"]
        saved = await svc.save_server(uid, server([(tree / "izinli", True)]))
        assert saved["paths"][-1] == {"path": str((tree / "izinli").resolve()), "write": True}
        assert saved["allow_network"] is True
        for bad, msg in [(tree / "yok", "bulunamadı"), (Path("/"), "kök dizin"), (data, "veri dizin")]:
            with pytest.raises(ValueError, match=msg):
                await svc.save_server(uid, server([(bad, False)], sid="kotu"))
        http = await svc.save_server(uid, {"id": "uzak", "transport": "http", "url": "https://mcp.ornek.com/mcp",
                                           "paths": [{"path": str(tree / "izinli")}]})
        assert http["paths"] == []                                              # http sunucusunda klasör anlamsız
        assert ServerConfig(id="a", command="x").paths == [] and ServerConfig(id="a", command="x").allow_network is True
    finally:
        await root.dispose()


async def test_require_sandbox_policy_blocks_unconfined_stdio(tmp_path, fake_llm):
    root, user, _ = await make_app(tmp_path / "a", fake_llm, sandbox={"mode": "none"}, mcp={"stdio_require_sandbox": True})
    try:
        runner = await connect(root, user, server())
        for _ in range(100):
            if runner.error:
                break
            await asyncio.sleep(0.05)
        assert "sandbox olmadan çalıştırılamaz" in (runner.error or "") and runner.state in ("error", "reconnecting")
        assert not runner.tool_names
    finally:
        await root.dispose()


async def test_without_sandbox_stdio_runs_unconfined_and_is_flagged(tmp_path, fake_llm, tree):
    root, user, _ = await make_app(tmp_path / "a", fake_llm, sandbox={"mode": "none"})
    try:
        runner = await connect(root, user, server())
        for _ in range(100):
            if runner.state == "connected":
                break
            await asyncio.sleep(0.05)
        assert runner.sandboxed is False and root.services["mcp"].list_servers(user["id"])[0]["runtime"]["sandboxed"] is False
        assert "GIZLI-ICERIK" in await tool(runner, "read", path=str(tree / "baska" / "gizli.txt"))     # kısıtsız: bilinen sınır
        assert root.services["mcp"].policy()["stdio_sandboxed"] is False
    finally:
        await root.dispose()


# ---------------------------------------------------------------- gerçek sınırlama (macOS Seatbelt)
@needs_seatbelt
async def test_stdio_server_only_sees_workspace_and_its_own_paths(tmp_path, fake_llm, tree):
    root, user, data = await make_app(tmp_path / "a", fake_llm,
                                      sandbox={"mode": "seatbelt", "extra_read_paths": [sys.base_prefix]})
    try:
        ws = root.services["workspace"].for_user(user["id"])
        runner = await connect(root, user, server([(tree / "izinli", False), (tree / "yazilabilir", True)]))
        assert runner.state == "connected" and runner.sandboxed is True
        assert root.services["mcp"].policy()["stdio_sandboxed"] is True
        where = json.loads(await tool(runner, "where"))
        assert where["cwd"] == str(ws.resolve()) and where["home"] == str(ws.resolve())       # cwd/HOME çalışma dizini
        assert "izinli-icerik" in await tool(runner, "read", path=str(tree / "izinli" / "alt" / "ok.txt"))   # alt klasör serbest
        denied = [await tool(runner, "read", path=str(tree / "baska" / "gizli.txt")),
                  await tool(runner, "read", path=str(tree / "izinli" / ".." / "baska" / "gizli.txt")),
                  await tool(runner, "read", path=str(data / "config.yaml")),
                  await tool(runner, "write", path=str(tree / "izinli" / "x.txt"), text="x"),     # okuma kökünde yazma
                  await tool(runner, "write", path=str(tree / "baska" / "x.txt"), text="x")]
        assert all("Operation not permitted" in d or "HATA" in d for d in denied), denied
        assert "GIZLI-ICERIK" not in "".join(denied) and "api_key" not in "".join(denied)
        assert not (tree / "izinli" / "x.txt").exists() and not (tree / "baska" / "x.txt").exists()
        assert await tool(runner, "write", path=str(tree / "yazilabilir" / "y.txt"), text="y") == "yazildi"
        assert (tree / "yazilabilir" / "y.txt").read_text(encoding="utf-8") == "y"
        assert await tool(runner, "write", path=str(ws / "calisma.txt"), text="w") == "yazildi"      # çalışma dizini yazılabilir
    finally:
        await root.dispose()


@needs_seatbelt
async def test_stdio_network_is_controlled_per_server_and_by_policy(tmp_path, fake_llm):
    srv = await asyncio.start_server(lambda r, w: w.close(), "127.0.0.1", 0)
    port = srv.sockets[0].getsockname()[1]
    try:
        root, user, _ = await make_app(tmp_path / "a", fake_llm, sandbox={"mode": "seatbelt", "extra_read_paths": [sys.base_prefix]})
        try:
            svc, uid = root.services["mcp"], user["id"]
            runner = await connect(root, user, server())                                   # varsayılan: ağ açık
            assert await tool(runner, "net", port=port) == "BAGLANDI"
            await svc.save_server(uid, server(allow_network=False))                        # sunucuya özel kapat → yeniden bağlanır
            for _ in range(100):
                r2 = svc.runners.get((uid, "dosya"))
                if r2 is not None and r2 is not runner and r2.state == "connected":
                    break
                await asyncio.sleep(0.05)
            assert "BAGLANDI" not in await tool(r2, "net", port=port)
        finally:
            await root.dispose()
        root, user, _ = await make_app(tmp_path / "b", fake_llm, sandbox={"mode": "seatbelt", "extra_read_paths": [sys.base_prefix]},
                                       mcp={"stdio_allow_network": False})                 # yönetici politikası hepsini kapatır
        try:
            runner = await connect(root, user, server(allow_network=True))
            assert "BAGLANDI" not in await tool(runner, "net", port=port)
        finally:
            await root.dispose()
    finally:
        srv.close()


@needs_seatbelt
async def test_sandbox_stdio_can_be_disabled_by_admin(tmp_path, fake_llm, tree):
    root, user, _ = await make_app(tmp_path / "a", fake_llm, sandbox={"mode": "seatbelt"}, mcp={"sandbox_stdio": False})
    try:
        runner = await connect(root, user, server())
        assert runner.sandboxed is False
        assert "GIZLI-ICERIK" in await tool(runner, "read", path=str(tree / "baska" / "gizli.txt"))
    finally:
        await root.dispose()


@needs_seatbelt
async def test_connection_test_runs_inside_the_sandbox_too(tmp_path, fake_llm, tree):
    root, user, _ = await make_app(tmp_path / "a", fake_llm, sandbox={"mode": "seatbelt", "extra_read_paths": [sys.base_prefix]})
    try:
        svc, uid = root.services["mcp"], user["id"]
        await svc.save_server(uid, server())
        res = await svc.test(uid, "dosya")
        assert res["ok"] and {t["name"] for t in res["tools"]} == {"read", "write", "where", "net"}
        no_paths = server()
        no_paths["paths"] = []                                                             # python'u bile başlatamaz: kısıtlı olduğunun kanıtı
        await svc.save_server(uid, no_paths)
        assert not (await svc.test(uid, "dosya"))["ok"]
    finally:
        await root.dispose()
