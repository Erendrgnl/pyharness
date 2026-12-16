"""Dosya yükleme: kullanıcının çalışma dizinine yazma, ad temizleme, çakışma, sınırlar, sembolik bağlantı saldırıları."""
from __future__ import annotations

import stat

import httpx
import pytest
import yaml
from harness.app import build
from harness.plugins.uploads import Config, safe_name

from conftest import CONFIG, POSIX_PERMS, make_link

H = {"X-Harness": "1"}


async def make_app(tmp_path, fake_llm, cfg=None):
    data = tmp_path / "data"
    data.mkdir()
    (data / "config.yaml").write_text(CONFIG, encoding="utf-8")
    (data / "profile.yaml").write_text(yaml.safe_dump({
        "bundles": ["base"], "overrides": [{"id": "uploads", "config": cfg or {}}]}), encoding="utf-8")
    root, _ = await build(data, extra_services={"llm_transport": fake_llm.transport})
    return root, data


async def login(root, name):
    await root.services["auth"].create_user(name, "parola1234", "user")
    c = httpx.AsyncClient(transport=httpx.ASGITransport(app=root.services["http"].app), base_url="http://test")
    assert (await c.post("/auth/login", json={"username": name, "password": "parola1234"})).status_code == 200
    return c


def ws(root, uid):
    return root.services["workspace"].for_user(uid)


@pytest.fixture
async def env(tmp_path, fake_llm):
    root, data = await make_app(tmp_path, fake_llm)
    ayse = await login(root, "ayse")
    me = (await ayse.post("/api/rpc/me/get", headers=H, json={})).json()["result"]
    yield root, ayse, me
    await ayse.aclose()
    await root.dispose()


async def up(c, name, content=b"merhaba", headers=H, **kw):
    return await c.post("/api/upload", params={"name": name}, content=content, headers=headers, **kw)


async def test_upload_lands_in_user_workspace_uploads(env):
    root, ayse, me = env
    uid = me["user"]["id"]
    assert me["features"]["uploads"] is True and me["upload_max_bytes"] == 25_000_000
    r = await up(ayse, "notlar.txt", b"icerik")
    assert r.status_code == 200 and r.json()["result"] == {"path": "uploads/notlar.txt", "name": "notlar.txt", "size": 6}
    f = ws(root, uid) / "uploads" / "notlar.txt"
    assert f.read_bytes() == b"icerik" and (not POSIX_PERMS or stat.S_IMODE(f.stat().st_mode) == 0o644)
    assert [p.name for p in (ws(root, uid) / "uploads").iterdir()] == ["notlar.txt"]    # geçici dosya kalmaz


async def test_agent_file_tool_can_read_uploaded_file(env, fake_llm):
    from fake_llm import call, text
    root, ayse, me = env
    uid = me["user"]["id"]
    await up(ayse, "veri.txt", b"gizli-veri")
    agent = await root.services["agents"].create(uid, mode="auto")
    fake_llm.script = [call("read_file", path="uploads/veri.txt"), text("okudum")]
    await agent.run("dosyayı oku", timeout=10)
    r = next(e["data"] for e in agent.session.events if e["type"] == "tool/result")
    assert not r["is_error"] and "gizli-veri" in r["content"]


async def test_requires_login_and_csrf_header(env, tmp_path):
    root, ayse, me = env
    anon = httpx.AsyncClient(transport=httpx.ASGITransport(app=root.services["http"].app), base_url="http://test")
    assert (await up(anon, "x.txt")).status_code == 401
    assert (await up(ayse, "x.txt", headers={})).status_code == 403
    assert not (ws(root, me["user"]["id"]) / "uploads" / "x.txt").exists()
    await anon.aclose()


async def test_collision_never_overwrites(env):
    root, ayse, me = env
    d = ws(root, me["user"]["id"]) / "uploads"
    names = [(await up(ayse, "a.txt", f"v{i}".encode())).json()["result"]["name"] for i in range(3)]
    assert names == ["a.txt", "a (1).txt", "a (2).txt"]
    assert [(d / n).read_bytes() for n in names] == [b"v0", b"v1", b"v2"]


@pytest.mark.parametrize("raw,expected", [
    ("../../etc/passwd", "passwd"), ("..\\..\\win.ini", "win.ini"), ("/abs/yol/x.md", "x.md"),
    (".bashrc", "bashrc"), ("..", "dosya"), ("", "dosya"), ("a\x00b\nc.txt", "abc.txt"),
    ("rapor 2024 ğüşiöç.pdf", "rapor 2024 ğüşiöç.pdf"),
])
def test_safe_name(raw, expected):
    assert safe_name(raw) == expected


def test_safe_name_truncates_long_names_keeping_extension():
    n = safe_name("a" * 300 + ".pdf")
    assert len(n) <= 120 and n.endswith(".pdf")


async def test_traversal_in_name_stays_inside_uploads(env, tmp_path):
    root, ayse, me = env
    r = await up(ayse, "../../../../pwned.txt")
    assert r.status_code == 200 and r.json()["result"]["path"] == "uploads/pwned.txt"
    assert not list(tmp_path.rglob("pwned.txt"))[1:]            # yalnızca uploads/ içinde bir kopya var


async def test_users_are_isolated(env):
    root, ayse, me = env
    mehmet = await login(root, "mehmet")
    await up(ayse, "ayse.txt")
    await up(mehmet, "mehmet.txt")
    m_uid = (await mehmet.post("/api/rpc/me/get", headers=H, json={})).json()["result"]["user"]["id"]
    assert [p.name for p in (ws(root, me["user"]["id"]) / "uploads").iterdir()] == ["ayse.txt"]
    assert [p.name for p in (ws(root, m_uid) / "uploads").iterdir()] == ["mehmet.txt"]
    await mehmet.aclose()


async def test_symlinked_uploads_dir_is_refused(env, tmp_path):
    root, ayse, me = env
    outside = tmp_path / "disarida"
    outside.mkdir()
    make_link(ws(root, me["user"]["id"]) / "uploads", outside)      # ajanın shell'den kurabileceği saldırı
    r = await up(ayse, "x.txt")
    assert r.status_code == 400 and "sembolik" in r.json()["error"]["message"]
    assert list(outside.iterdir()) == []


async def test_dangling_symlink_with_same_name_is_not_followed(env, tmp_path):
    root, ayse, me = env
    d = ws(root, me["user"]["id"]) / "uploads"
    d.mkdir()
    target = tmp_path / "hedef.txt"
    make_link(d / "x.txt", target)                                  # hedefi henüz olmayan sembolik bağlantı
    r = await up(ayse, "x.txt", b"veri")
    assert r.status_code == 200 and r.json()["result"]["name"] == "x (1).txt"
    assert not target.exists()


async def test_size_limit_declared_and_streamed(tmp_path, fake_llm):
    root, _ = await make_app(tmp_path, fake_llm, {"max_mb": 1})
    c = await login(root, "ayse")
    try:
        d = ws(root, 1)
        big = b"x" * 1_000_001
        r = await up(c, "buyuk.bin", big)
        assert r.status_code == 413 and "en fazla 1 MB" in r.json()["error"]["message"]

        async def gen():                                            # Content-Length olmadan (parça parça)
            for _ in range(11):
                yield b"y" * 100_000
        r = await up(c, "akis.bin", gen())
        assert r.status_code == 413
        assert list((d / "uploads").iterdir()) == []                # yarım kalan dosya silinir
        assert (await up(c, "kucuk.bin", b"z" * 999_999)).status_code == 200
    finally:
        await c.aclose()
        await root.dispose()


async def test_user_quota(tmp_path, fake_llm):
    root, _ = await make_app(tmp_path, fake_llm, {"max_mb": 1, "user_quota_mb": 1})
    c = await login(root, "ayse")
    try:
        assert (await up(c, "a.bin", b"x" * 600_000)).status_code == 200
        r = await up(c, "b.bin", b"x" * 600_000)
        assert r.status_code == 413 and "kota" in r.json()["error"]["message"]
    finally:
        await c.aclose()
        await root.dispose()


async def test_plugin_off_hides_feature(tmp_path, fake_llm):
    root, data = await make_app(tmp_path, fake_llm)
    await root.dispose()
    (data / "profile.yaml").write_text(yaml.safe_dump({"bundles": ["base"], "overrides": [{"id": "uploads", "disabled": True}]}), encoding="utf-8")
    root2, _ = await build(data, extra_services={"llm_transport": fake_llm.transport})
    try:
        c = await login(root2, "ayse")
        me = (await c.post("/api/rpc/me/get", headers=H, json={})).json()["result"]
        assert me["features"]["uploads"] is False and me["upload_max_bytes"] == 0
        assert (await up(c, "x.txt")).status_code in (404, 405)
        await c.aclose()
    finally:
        await root2.dispose()


def test_config_validation():
    assert Config().max_mb == 25 and Config().subdir == "uploads"
    with pytest.raises(ValueError):
        Config(subdir="../x")
