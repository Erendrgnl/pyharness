"""Dosya indirme: send_file/write_file meta'sı, indirme rotasının yetki ve yol güvenliği."""
from __future__ import annotations

import os
from urllib.parse import quote

import httpx
import pytest
import yaml
from fake_llm import call, text
from harness.app import build
from harness.plugins.downloads import Config

from conftest import CONFIG

H = {"X-Harness": "1"}


async def make_app(tmp_path, fake_llm, cfg=None):
    data = tmp_path / "data"
    data.mkdir()
    (data / "config.yaml").write_text(CONFIG, encoding="utf-8")
    (data / "profile.yaml").write_text(yaml.safe_dump({
        "bundles": ["base"], "overrides": [{"id": "downloads", "config": cfg or {}}]}), encoding="utf-8")
    root, _ = await build(data, extra_services={"llm_transport": fake_llm.transport})
    return root, data


async def login(root, name):
    u = await root.services["auth"].create_user(name, "parola1234", "user")
    c = httpx.AsyncClient(transport=httpx.ASGITransport(app=root.services["http"].app), base_url="http://test")
    assert (await c.post("/auth/login", json={"username": name, "password": "parola1234"})).status_code == 200
    return c, u


def get(c, sid, path):
    return c.get(f"/api/download?session={sid}&path={quote(path)}")


@pytest.fixture
async def env(tmp_path, fake_llm):
    root, data = await make_app(tmp_path, fake_llm)
    c, u = await login(root, "ayse")
    agent = await root.services["agents"].create(u["id"], mode="auto")
    ws = root.services["workspace"].for_user(u["id"])
    yield root, data, c, u, agent, ws
    await c.aclose()
    await root.dispose()


async def test_send_file_logs_meta_and_download_works(env, fake_llm):
    root, _, c, u, agent, ws = env
    (ws / "rapor.csv").write_text("a,b\n1,2\n", encoding="utf-8")
    fake_llm.script = [call("send_file", path="rapor.csv", note="aylık rapor"), text("hazır")]
    await agent.run("raporu ver", timeout=10)
    res = next(e["data"] for e in agent.session.events if e["type"] == "tool/result")
    assert not res["is_error"] and res["meta"]["file"] == {"path": "rapor.csv", "name": "rapor.csv", "size": 8, "note": "aylık rapor"}
    r = await get(c, agent.id, res["meta"]["file"]["path"])
    assert r.status_code == 200 and r.content == b"a,b\n1,2\n"
    assert r.headers["content-type"] == "application/octet-stream" and "attachment" in r.headers["content-disposition"]
    assert "rapor.csv" in r.headers["content-disposition"] and r.headers["x-content-type-options"] == "nosniff"


async def test_write_file_alone_offers_no_download(env, fake_llm):
    root, _, c, u, agent, ws = env
    fake_llm.script = [call("write_file", path="notlar/ozet.md", content="# Özet"), text("yazdım")]
    await agent.run("yaz", timeout=10)
    res = next(e["data"] for e in agent.session.events if e["type"] == "tool/result")
    assert not res["is_error"] and "file" not in res["meta"]            # yalnızca send_file indirme sunar
    assert (ws / "notlar" / "ozet.md").exists()


async def test_send_file_errors(env, fake_llm):
    root, _, c, u, agent, ws = env
    (ws / "klasor").mkdir()
    fake_llm.script = [call("send_file", path="yok.txt"), call("send_file", path="klasor"), text("x")]
    await agent.run("dene", timeout=10)
    res = [e["data"] for e in agent.session.events if e["type"] == "tool/result"]
    assert all(r["is_error"] for r in res) and not any(r["meta"].get("file") for r in res)


async def test_html_is_never_served_inline(env):
    root, _, c, u, agent, ws = env
    (ws / "x.html").write_text("<script>alert(1)</script>", encoding="utf-8")
    r = await get(c, agent.id, "x.html")
    assert r.headers["content-type"] == "application/octet-stream" and r.headers["content-disposition"].startswith("attachment")


async def test_non_ascii_filename(env):
    root, _, c, u, agent, ws = env
    (ws / "rapör şubat.txt").write_text("v", encoding="utf-8")
    r = await get(c, agent.id, "rapör şubat.txt")
    assert r.status_code == 200 and "attachment" in r.headers["content-disposition"] and r.content == b"v"


async def test_requires_login_and_own_session(env):
    root, _, c, u, agent, ws = env
    (ws / "a.txt").write_text("gizli", encoding="utf-8")
    anon = httpx.AsyncClient(transport=httpx.ASGITransport(app=root.services["http"].app), base_url="http://test")
    assert (await get(anon, agent.id, "a.txt")).status_code == 401
    m, _ = await login(root, "mehmet")
    r = await get(m, agent.id, "a.txt")                         # başkasının oturumu
    assert r.status_code == 404 and "gizli" not in r.text
    assert (await m.get("/api/download")).status_code == 400
    await anon.aclose()
    await m.aclose()


async def test_cannot_escape_workspace_or_read_data_dir(env, tmp_path):
    root, data, c, u, agent, ws = env
    outside = tmp_path / "disarida.txt"
    outside.write_text("dışarıda", encoding="utf-8")
    for bad in ("../disarida.txt", str(outside), "../../../../etc/passwd", str(data / "config.yaml"),
                str(data / "secret.key"), "/proc/self/environ", "~/.ssh/id_rsa"):
        r = await get(c, agent.id, bad)
        assert r.status_code in (403, 404) and "dışarıda" not in r.text and "api_key" not in r.text, bad
    assert (await get(c, agent.id, str(data / "config.yaml"))).status_code == 403


async def test_symlink_pointing_outside_is_refused(env, tmp_path):
    root, _, c, u, agent, ws = env
    outside = tmp_path / "sir.txt"
    outside.write_text("sızdırma", encoding="utf-8")
    os.symlink(outside, ws / "kisayol.txt")                      # ajanın shell ile kurabileceği saldırı
    r = await get(c, agent.id, "kisayol.txt")
    assert r.status_code == 403 and "sızdırma" not in r.text


async def test_directory_and_missing_file(env):
    root, _, c, u, agent, ws = env
    (ws / "d").mkdir()
    assert (await get(c, agent.id, "d")).status_code == 404
    assert (await get(c, agent.id, "yok.txt")).status_code == 404


async def test_granted_folder_is_downloadable_only_in_that_session(env, tmp_path):
    root, _, c, u, agent, ws = env
    shared = tmp_path / "paylasilan"
    shared.mkdir()
    (shared / "r.txt").write_text("izinli", encoding="utf-8")
    other = await root.services["agents"].create(u["id"], mode="auto")
    assert (await get(c, agent.id, str(shared / "r.txt"))).status_code == 403
    await root.services["access"].grant(agent, str(shared), False, by="test")
    assert (await get(c, agent.id, str(shared / "r.txt"))).content == b"izinli"
    assert (await get(c, other.id, str(shared / "r.txt"))).status_code == 403      # izin oturuma özel


async def test_size_limit(tmp_path, fake_llm):
    root, _ = await make_app(tmp_path, fake_llm, {"max_mb": 1})
    c, u = await login(root, "ayse")
    try:
        agent = await root.services["agents"].create(u["id"], mode="auto")
        ws = root.services["workspace"].for_user(u["id"])
        (ws / "buyuk.bin").write_bytes(b"x" * 1_000_001)
        (ws / "kucuk.bin").write_bytes(b"x" * 999_999)
        assert (await get(c, agent.id, "buyuk.bin")).status_code == 413
        assert (await get(c, agent.id, "kucuk.bin")).status_code == 200
    finally:
        await c.aclose()
        await root.dispose()


def test_config():
    assert Config().max_mb == 200
