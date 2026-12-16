"""HTTP: giriş, CSRF, RPC ve API anahtarlı dış API."""
from __future__ import annotations

import asyncio
import json

import httpx
from fake_llm import call, text

H = {"X-Harness": "1"}


def client(root) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=root.services["http"].app), base_url="http://test")


async def login(c: httpx.AsyncClient) -> None:
    r = await c.post("/auth/login", json={"username": "ayse", "password": "parola1234"})
    assert r.status_code == 200, r.text


async def test_login_rpc_and_csrf(app, user, fake_llm):
    root, _ = app
    fake_llm.script = [text("selam")]
    async with client(root) as c:
        r = await c.post("/api/rpc/me/get", headers=H)
        assert r.status_code == 401
        bad = await c.post("/auth/login", json={"username": "ayse", "password": "yanlis"})
        assert bad.status_code == 401
        await login(c)
        r = await c.post("/api/rpc/me/get")  # CSRF başlığı yok
        assert r.status_code == 403
        me = (await c.post("/api/rpc/me/get", headers=H)).json()["result"]
        assert me["user"]["username"] == "ayse" and me["features"]["plugins"] is True
        s = (await c.post("/api/rpc/sessions/create", headers=H, json={"args": {"mode": "auto"}})).json()["result"]
        r = await c.post("/api/rpc/sessions/send", headers=H, json={"args": {"session_id": s["id"], "content": "merhaba"}})
        assert r.json()["ok"]
        await root.services["agents"].get(s["id"]).wait_idle(5)
        got = (await c.post("/api/rpc/sessions/get", headers=H, json={"args": {"session_id": s["id"]}})).json()["result"]
        assert got["events"][-2]["data"]["content"] == "selam"
        r = await c.post("/api/rpc/sessions/get", headers=H, json={"args": {"session_id": s["id"], "x": 1}})
        assert r.status_code == 400  # fazladan argüman reddedilir
        plugins = (await c.post("/api/rpc/plugins/list", headers=H)).json()["result"]
        assert any(p["id"] == "scheduler" and p["state"] == "running" for p in plugins["plugins"])


async def test_chat_with_subagent_profile_uses_its_model_and_instructions(app, user, fake_llm):
    root, _ = app
    await root.services["subagents"].save(user["id"], name="selamlayici", description="Selam verir",
                                          instructions="Her yanıtı MERHABA ile başlat.", model="fake/m2")
    seen = {}

    def responder(body):
        seen["model"], seen["sys"] = body["model"], body["messages"][0]["content"]
        return text("MERHABA")

    fake_llm.script = [responder]
    async with client(root) as c:
        await login(c)
        s = (await c.post("/api/rpc/sessions/create", headers=H, json={"args": {"profile": "selamlayici"}})).json()["result"]
        assert s["profile"] == "selamlayici" and s["model"] == "fake/m2"            # profilin modeli
        await c.post("/api/rpc/sessions/send", headers=H, json={"args": {"session_id": s["id"], "content": "selam"}})
        await root.services["agents"].get(s["id"]).wait_idle(5)
    assert seen["model"] == "m2" and "# Rolün: selamlayici\nHer yanıtı MERHABA ile başlat." in seen["sys"]


async def test_non_admin_cannot_manage_plugins(app, user):
    root, _ = app
    await root.services["auth"].create_user("mehmet", "parola1234", "user")
    async with client(root) as c:
        await c.post("/auth/login", json={"username": "mehmet", "password": "parola1234"})
        r = await c.post("/api/rpc/plugins/list", headers=H)
        assert r.status_code == 403
        me = (await c.post("/api/rpc/me/get", headers=H)).json()["result"]
        assert me["features"]["plugins"] is False


async def test_public_api_with_config_keys(app, user, fake_llm):
    from conftest import FULL_KEY, RO_KEY
    root, _ = app
    ro = {"Authorization": f"Bearer {RO_KEY}"}
    full = {"Authorization": f"Bearer {FULL_KEY}"}
    async with client(root) as c:
        assert (await c.get("/v1/models")).status_code == 401
        assert (await c.get("/v1/models", headers={"Authorization": "Bearer hk_yanlis"})).status_code == 401
        r = await c.get("/v1/models", headers=ro)
        assert r.json()["default"] == "fake/m1"

        # salt okunur anahtar auto mod isteyemez
        r = await c.post("/v1/runs", headers=ro, json={"prompt": "x", "mode": "auto"})
        assert r.status_code == 403

        # salt okunur anahtarla yazma aracı reddedilir
        fake_llm.script = [call("write_file", path="y.txt", content="1"), text("yazamadım")]
        r = await c.post("/v1/runs", headers=ro, json={"prompt": "yaz"})
        body = r.json()
        assert body["status"] == "stop" and body["output"] == "yazamadım"
        ws = root.services["workspace"].for_user(user["id"])
        assert not (ws / "y.txt").exists()

        # tam yetkili anahtar (ortam değişkeninden) yazabilir; aynı oturumda devam edilebilir
        fake_llm.script = [call("write_file", path="y.txt", content="1"), text("yazdım")]
        r = await c.post("/v1/runs", headers=full, json={"prompt": "yaz"})
        assert r.json()["output"] == "yazdım" and (ws / "y.txt").exists()
        sid = r.json()["session_id"]
        fake_llm.script = [text("devam")]
        r = await c.post("/v1/runs", headers=full, json={"prompt": "devam et", "session_id": sid})
        assert r.json()["output"] == "devam"
        r = await c.get(f"/v1/sessions/{sid}", headers=full)
        assert r.json()["output"] == "devam"

        # SSE akışı
        fake_llm.script = [text("akış metni")]
        chunks = []
        async with c.stream("POST", "/v1/runs", headers=full, json={"prompt": "akıt", "stream": True}) as resp:
            async for line in resp.aiter_lines():
                chunks.append(line)
        events = [l[7:] for l in chunks if l.startswith("event: ")]
        assert events[0] == "session" and events[-1] == "end"
        end = json.loads([l for l in chunks if l.startswith("data: ")][-1][6:])
        assert end["output"] == "akış metni"

        # config'ten anahtar silinince (yeniden başlatmadan) geçersiz olur
        cfg = root.data_dir / "config.yaml"
        text_ = cfg.read_text(encoding="utf-8")
        cfg.write_text(text_.replace("key_env: TEST_HARNESS_CI_KEY", "key_env: YOK_BOYLE_BIR_DEGISKEN"), encoding="utf-8")
        import os
        os.utime(cfg, (os.path.getmtime(cfg) + 5, os.path.getmtime(cfg) + 5))
        assert (await c.get("/v1/models", headers=full)).status_code == 401
    await asyncio.sleep(0)


async def test_trajectory_rpc(app, user, fake_llm):
    root, _ = app
    fake_llm.script = [call("bash", command="echo izleme"), text("bitti")]
    async with client(root) as c:
        await login(c)
        s = (await c.post("/api/rpc/sessions/create", headers=H, json={"args": {"mode": "auto"}})).json()["result"]
        await c.post("/api/rpc/sessions/send", headers=H, json={"args": {"session_id": s["id"], "content": "çalıştır"}})
        await root.services["agents"].get(s["id"]).wait_idle(5)
        got = (await c.post("/api/rpc/sessions/get", headers=H, json={"args": {"session_id": s["id"]}})).json()["result"]
        sysmsg = next(e for e in got["events"] if e["type"] == "system/message")
        assert sysmsg["data"].get("slim") and "content" not in sysmsg["data"]  # sistem prompt'u kırpılmış
        am = next(e for e in got["events"] if e["type"] == "assistant/message")
        assert am["data"]["timing"]["start"] <= am["data"]["timing"]["end"]
        assert am["data"]["request"]["tools"] and am["data"]["request"]["attempts"] == 1
        tr = next(e for e in got["events"] if e["type"] == "tool/result")
        assert tr["data"]["meta"]["approval"] == "tam yetki modu" and tr["data"]["meta"]["end"] >= tr["data"]["meta"]["start"]
        req = (await c.post("/api/rpc/sessions/request", headers=H,
                            json={"args": {"session_id": s["id"], "seq": am["seq"]}})).json()["result"]
        assert req["messages"][0]["role"] == "system" and req["messages"][-1]["content"] == "çalıştır"
        full = (await c.post("/api/rpc/sessions/event", headers=H,
                             json={"args": {"session_id": s["id"], "seq": sysmsg["seq"]}})).json()["result"]
        assert "content" in full["data"]
