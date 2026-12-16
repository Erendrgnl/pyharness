"""Dosya sunumu: /files rotası, erişim kuralları, güvenlik başlıkları, present_file aracı."""
from __future__ import annotations

import zipfile

import httpx
from conftest import make_link
from fake_llm import call, text
from test_http import H, client, login


async def make_agent(root, user, mode="auto"):
    return await root.services["agents"].create(user["id"], origin="web", mode=mode)


def url(agent, path) -> str:
    return f"/files/{agent.id}"


async def test_serves_workspace_files_with_types(app, user):
    root, _ = app
    agent = await make_agent(root, user)
    ws = agent.workspace
    (ws / "a.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 20)
    (ws / "k.py").write_bytes(b"print(1)\n")
    (ws / "r.docx").write_bytes(b"PK\x03\x04")
    async with client(root) as c:
        assert (await c.get(url(agent, "a.png"), params={"p": "a.png"})).status_code == 401  # giriş yok
        await login(c)
        r = await c.get(url(agent, "a.png"), params={"p": "a.png"})
        assert r.status_code == 200 and r.headers["content-type"] == "image/png"
        assert r.headers["x-content-type-options"] == "nosniff"
        r = await c.get(url(agent, "k.py"), params={"p": "k.py"})
        assert r.headers["content-type"].startswith("text/plain") and r.text == "print(1)\n"
        r = await c.get(url(agent, "r.docx"), params={"p": "r.docx"})
        assert "wordprocessingml" in r.headers["content-type"]
        r = await c.get(url(agent, "r.docx"), params={"p": "r.docx", "dl": "1"})
        assert r.headers["content-disposition"].startswith("attachment")
        # aralık isteği (video ileri sarma)
        r = await c.get(url(agent, "k.py"), params={"p": "k.py"}, headers={"Range": "bytes=0-4"})
        assert r.status_code == 206 and r.text == "print"


async def test_html_and_svg_are_sandboxed(app, user):
    root, _ = app
    agent = await make_agent(root, user)
    (agent.workspace / "s.html").write_text("<script>fetch('/api/rpc/me/get')</script>", encoding="utf-8")
    (agent.workspace / "i.svg").write_text("<svg xmlns='http://www.w3.org/2000/svg'/>", encoding="utf-8")
    async with client(root) as c:
        await login(c)
        for name in ("s.html", "i.svg"):
            r = await c.get(url(agent, name), params={"p": name})
            assert r.status_code == 200
            csp = r.headers["content-security-policy"]
            assert csp.startswith("sandbox allow-scripts") and "allow-same-origin" not in csp
            assert "connect-src" not in csp and "default-src 'none'" in csp  # ağ istekleri kapalı


async def test_access_rules(app, user, tmp_path):
    root, _ = app
    agent = await make_agent(root, user)
    outside = tmp_path / "dis"
    outside.mkdir()
    (outside / "gizli.txt").write_text("x", encoding="utf-8")
    (agent.workspace / "ok.txt").write_text("ok", encoding="utf-8")
    make_link(agent.workspace / "link.txt", outside / "gizli.txt")
    other = await root.services["auth"].create_user("mehmet", "parola1234", "user")
    other_agent = await root.services["agents"].create(other["id"], origin="web", mode="auto")
    (other_agent.workspace / "benim.txt").write_text("mehmetin", encoding="utf-8")
    async with client(root) as c:
        await login(c)
        for p in (str(outside / "gizli.txt"), "../../../../etc/passwd", "link.txt", "yok.txt", ".", "/etc/hosts",
                  str(root.data_dir / "config.yaml"), str(other_agent.workspace / "benim.txt")):
            r = await c.get(url(agent, p), params={"p": p})
            assert r.status_code == 404, p
        # başkasının oturumu
        r = await c.get(f"/files/{other_agent.id}", params={"p": "benim.txt"})
        assert r.status_code == 404
        # oturumda izin verilince erişilir
        await root.services["access"].grant(agent, str(outside), False, by="test")
        r = await c.get(url(agent, "g"), params={"p": str(outside / "gizli.txt")})
        assert r.status_code == 200 and r.text == "x"


async def test_info_rpc(app, user):
    root, _ = app
    agent = await make_agent(root, user)
    with zipfile.ZipFile(agent.workspace / "s.pptx", "w") as z:
        z.writestr("a", "b")
    async with client(root) as c:
        await login(c)
        r = await c.post("/api/rpc/files/info", headers=H, json={"args": {"session_id": agent.id, "path": "s.pptx"}})
        info = r.json()["result"]
        assert info["kind"] == "pptx" and info["name"] == "s.pptx" and info["url"].startswith(f"/files/{agent.id}?p=")
        r = await c.post("/api/rpc/files/info", headers=H, json={"args": {"session_id": agent.id, "path": "/etc/hosts"}})
        assert r.status_code == 404


async def test_present_file_tool(app, user, fake_llm, tmp_path):
    root, _ = app
    fake_llm.script = [call("write_file", path="rapor.html", content="<h1>x</h1>"),
                       call("present_file", path="rapor.html", title="Rapor"), text("gösterdim")]
    agent = await make_agent(root, user)
    await agent.run("rapor", timeout=10)
    results = [e["data"] for e in agent.session.events if e["type"] == "tool/result"]
    info = results[1]["meta"]["present"]
    assert info["kind"] == "html" and info["title"] == "Rapor" and info["display"] == "rapor.html"
    async with client(root) as c:
        await login(c)
        assert (await c.get(info["url"])).status_code == 200
    assert any("present_file" in t["function"]["name"] for t in fake_llm.requests[0]["tools"])
    assert "Sohbette gösterim" in fake_llm.requests[0]["messages"][0]["content"]


async def test_present_outside_file_once_grants_only_that_file(app, user, fake_llm, tmp_path):
    root, _ = app
    outside = tmp_path / "dis"
    outside.mkdir()
    (outside / "a.png").write_bytes(b"x")
    (outside / "b.png").write_bytes(b"y")
    agent = await make_agent(root, user, mode="auto")
    agent.interactive = False
    fake_llm.script = [call("present_file", path=str(outside / "a.png")), text("tamam")]
    await agent.run("göster", timeout=10)
    res = next(e for e in agent.session.events if e["type"] == "tool/result")["data"]
    assert res["is_error"]  # etkileşimsiz oturum dışarıya izin isteyemez
    assert "present" not in res.get("meta", {})
    assert agent.grants == []
