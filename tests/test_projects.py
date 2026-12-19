"""Projeler: orkestratör planı, paralel çalıştırma, bağımlılıklar, token takibi, iptal, erişim."""
from __future__ import annotations

import asyncio
import json

import pytest
from fake_llm import FakeLLM
from test_http import H, client, login


def _tool_msgs(body):
    return [m for m in body["messages"] if m["role"] == "tool"]


def tc(name, **args):
    return {"tool_calls": [{"name": name, "arguments": args}]}


def make_smart(plan_batches, finish_status="done"):
    """Orkestratör: her partiyi planla → çalıştır; sonunda bitir. Görev ajanı: görev anahtarını yankılar."""
    def smart(body):
        tools = {t["function"]["name"] for t in body.get("tools") or []}
        last_user = next((m["content"] for m in reversed(body["messages"]) if m["role"] == "user"), "")
        if "project_plan" in tools:
            n = len(_tool_msgs(body))
            if n < 2 * len(plan_batches):
                batch = plan_batches[n // 2]
                return tc("project_plan", tasks=batch) if n % 2 == 0 else tc("project_run")
            if n == 2 * len(plan_batches):
                return tc("project_finish", summary="hepsi tamam", status=finish_status)
            return {"content": "proje bitti"}
        marker = "Görev ("
        key = last_user.split(marker, 1)[1].split(")", 1)[0] if marker in last_user else "?"
        return {"content": f"sonuç-{key}"}
    return smart


def diamond():
    return [[
        {"key": "a", "title": "A işi", "description": "a'yı yap"},
        {"key": "b", "title": "B işi", "description": "b'yi yap"},
        {"key": "c", "title": "C işi", "description": "c'yi yap", "depends_on": ["a", "b"]},
    ]]


async def wait_status(svc, owner, pid, want=("done", "partial", "failed", "cancelled"), timeout=10):
    for _ in range(int(timeout / 0.05)):
        p = await svc.row(owner, pid)
        rt = svc.runs.get(pid)
        # orkestratörün turu da bitmiş olmalı (project_finish sonrası son yanıt token sayımını değiştirir)
        if p["status"] in want and (rt is None or rt.main is None or rt.main.done()):
            return await svc.row(owner, pid)
        await asyncio.sleep(0.05)
    raise AssertionError(f"zaman aşımı: {p['status']}")


async def run_project(root, user, fake_llm, batches, **kw):
    fake_llm.script = [make_smart(batches, kw.pop("finish_status", "done"))] * 60
    svc = root.services["projects"]
    p = await svc.create(user["id"], name_="Deneme", prompt="işi böl", model=None, mode="auto",
                         max_parallel=kw.pop("max_parallel", 3), agents=kw.pop("agents", None))
    await svc.start(user["id"], p["id"])
    return svc, p["id"], await wait_status(svc, user["id"], p["id"])


async def test_diamond_flow_tokens_and_dependencies(app, user, fake_llm):
    root, _ = app
    svc, pid, p = await run_project(root, user, fake_llm, diamond())
    assert p["status"] == "done" and p["summary"] == "hepsi tamam"
    data = await svc.get(user["id"], pid)
    tasks = {t["key"]: t for t in data["tasks"]}
    assert {k: t["status"] for k, t in tasks.items()} == {"a": "done", "b": "done", "c": "done"}
    assert tasks["a"]["result"] == "sonuç-a" and tasks["c"]["depends_on"] == ["a", "b"]
    assert all(t["session_id"] for t in tasks.values())
    # c, a ve b'nin sonuçlarını isteminde görmeli
    c_prompt = next(m["content"] for r in fake_llm.requests for m in r["messages"]
                    if m["role"] == "user" and "Görev (c)" in str(m["content"]))
    assert "sonuç-a" in c_prompt and "sonuç-b" in c_prompt and f"projeler/{pid}/" in c_prompt
    # token: her model çağrısı 10 girdi + 5 çıktı; toplam proje = görevler + orkestratör
    assert all(t["tokens_in"] == 10 and t["tokens_out"] == 5 for t in tasks.values())
    assert p["tokens_in"] >= 30 + 10 * 3 and p["tokens_out"] == p["tokens_in"] // 2
    assert data["series"] and data["series"][-1][1] == p["tokens_in"]
    kinds = [e["kind"] for e in data["events"]]
    assert kinds.count("task_start") == 3 and kinds.count("task_done") == 3 and "plan" in kinds
    assert kinds[0] == "project" and [k for k in kinds if k != "note"][-1] == "project"
    # c yalnızca a ve b'den sonra başladı
    order = [(e["kind"], e["task_key"]) for e in data["events"] if e["kind"] in ("task_start", "task_done")]
    assert order.index(("task_start", "c")) > order.index(("task_done", "a"))
    assert order.index(("task_start", "c")) > order.index(("task_done", "b"))


async def test_parallelism_is_bounded(app, user, fake_llm, monkeypatch):
    from harness.plugins.agents import Agent
    orig = Agent.run
    state = {"now": 0, "max": 0}

    async def slow(self, *a, **k):
        if self.session.meta.get("origin") != "subagent":
            return await orig(self, *a, **k)
        state["now"] += 1
        state["max"] = max(state["max"], state["now"])
        try:
            await asyncio.sleep(0.1)
            return await orig(self, *a, **k)
        finally:
            state["now"] -= 1

    monkeypatch.setattr(Agent, "run", slow)
    root, _ = app
    batch = [[{"key": f"t{i}", "title": f"T{i}", "description": "x"} for i in range(5)]]
    await run_project(root, user, fake_llm, batch, max_parallel=2)
    assert state["max"] == 2
    state["max"] = 0
    await run_project(root, user, fake_llm, batch, max_parallel=5)
    assert state["max"] == 5


async def test_failed_task_skips_dependents_and_marks_partial(app, user, fake_llm, monkeypatch):
    from harness.plugins.agents import Agent
    orig = Agent.run

    async def flaky(self, content, *a, **k):
        if self.session.meta.get("origin") == "subagent" and "Görev (a)" in str(content):
            return {"session_id": self.id, "status": "error", "output": "", "error": "boom"}
        return await orig(self, content, *a, **k)

    monkeypatch.setattr(Agent, "run", flaky)
    root, _ = app
    svc, pid, p = await run_project(root, user, fake_llm, diamond())
    tasks = {t["key"]: t for t in (await svc.get(user["id"], pid))["tasks"]}
    assert tasks["a"]["status"] == "failed" and tasks["a"]["error"] == "boom"
    assert tasks["b"]["status"] == "done"
    assert tasks["c"]["status"] == "skipped"
    assert p["status"] == "partial"        # orkestratör "done" dese de başarısız görev varsa kısmi


async def test_plan_validation_errors_come_back_to_orchestrator(app, user, fake_llm):
    root, _ = app
    seq = [
        tc("project_plan", tasks=[{"key": "x", "title": "X", "description": "d", "agent": "yok-ajan"}]),
        tc("project_plan", tasks=[{"key": "y", "title": "Y", "description": "d", "depends_on": ["z"]}]),
        tc("project_plan", tasks=[{"key": "p", "title": "P", "description": "d", "depends_on": ["q"]},
                                  {"key": "q", "title": "Q", "description": "d", "depends_on": ["p"]}]),
        tc("project_plan", tasks=[{"key": "ok", "title": "OK", "description": "d"}]),
        tc("project_plan", tasks=[{"key": "ok", "title": "OK2", "description": "d"}]),   # yinelenen anahtar
        tc("project_run"),
        tc("project_finish", summary="bitti"),
    ]

    def route(body):
        tools = {t["function"]["name"] for t in body.get("tools") or []}
        if "project_plan" in tools:
            n = len(_tool_msgs(body))
            return seq[n] if n < len(seq) else {"content": "son"}
        return {"content": "sonuç"}

    fake_llm.script = [route] * 40
    svc = root.services["projects"]
    p = await svc.create(user["id"], name_="Hata", prompt="dene", model=None, mode="auto", max_parallel=2, agents=None)
    await svc.start(user["id"], p["id"])
    done = await wait_status(svc, user["id"], p["id"])
    assert done["status"] == "done"
    orch = root.services["agents"].get(done["orchestrator_sid"])
    results = [e["data"] for e in orch.session.events if e["type"] == "tool/result"]
    assert results[0]["is_error"] and "kullanılabilir bir ajan değil" in results[0]["content"]
    assert "bilinmeyen göreve bağlı: z" in results[1]["content"]
    assert "döngü" in results[2]["content"]
    assert "1 görev eklendi" in results[3]["content"]
    assert "zaten var" in results[4]["content"]
    assert [t["key"] for t in (await svc.get(user["id"], p["id"]))["tasks"]] == ["ok"]


async def test_tool_visibility_and_orchestrator_is_restricted(app, user, fake_llm):
    root, _ = app
    normal = await root.services["agents"].create(user["id"], origin="web", mode="auto")
    names = {t["function"]["name"] for t in root.services["tools"].schemas(normal)}
    assert "bash" in names and not names & {"project_plan", "project_run", "project_finish"}
    fake_llm.script = [make_smart(diamond())] * 30
    svc = root.services["projects"]
    p = await svc.create(user["id"], name_="G", prompt="x", model=None, mode="auto", max_parallel=2, agents=None)
    await svc.start(user["id"], p["id"])
    await wait_status(svc, user["id"], p["id"])
    first = fake_llm.requests[0]
    orch_tools = {t["function"]["name"] for t in first["tools"]}
    assert {"project_plan", "project_run", "project_finish", "read_file"} <= orch_tools
    assert not orch_tools & {"bash", "write_file", "edit_file", "spawn_agents"}
    assert "Proje orkestratörü" in first["messages"][0]["content"]
    # görev ajanı tam araçları görür ama proje araçlarını görmez
    child_req = next(r for r in fake_llm.requests if "project_plan" not in {t["function"]["name"] for t in r["tools"]})
    child_tools = {t["function"]["name"] for t in child_req["tools"]}
    assert {"bash", "write_file"} <= child_tools and not child_tools & {"project_plan", "project_run"}


async def test_cancel_running_project(app, user, fake_llm, monkeypatch):
    from harness.plugins.agents import Agent
    orig = Agent.run

    async def hang(self, *a, **k):
        if self.session.meta.get("origin") == "subagent":
            await asyncio.sleep(30)
        return await orig(self, *a, **k)

    monkeypatch.setattr(Agent, "run", hang)
    root, _ = app
    fake_llm.script = [make_smart(diamond())] * 30
    svc = root.services["projects"]
    p = await svc.create(user["id"], name_="İptal", prompt="x", model=None, mode="auto", max_parallel=3, agents=None)
    await svc.start(user["id"], p["id"])
    for _ in range(100):
        tasks = (await svc.get(user["id"], p["id"]))["tasks"]
        if tasks and all(t["status"] == "running" for t in tasks if t["key"] in ("a", "b")) and len(tasks) == 3:
            break
        await asyncio.sleep(0.05)
    await svc.cancel(user["id"], p["id"])
    data = await svc.get(user["id"], p["id"])
    assert data["project"]["status"] == "cancelled" and data["live"] is True or data["project"]["status"] == "cancelled"
    assert {t["status"] for t in data["tasks"]} == {"cancelled"}
    with pytest.raises(ValueError):
        await svc.cancel(user["id"], p["id"])       # artık çalışmıyor


async def test_rpc_isolation_and_lifecycle(app, user, fake_llm):
    root, _ = app
    fake_llm.script = [make_smart(diamond())] * 40
    await root.services["auth"].create_user("mehmet", "parola1234", "user")
    async with client(root) as c:
        await login(c)
        r = await c.post("/api/rpc/projects/create", headers=H, json={"args": {"name": "RPC", "prompt": "yap", "max_parallel": 2}})
        proj = r.json()["result"]
        assert proj["status"] == "running"
        svc = root.services["projects"]
        await wait_status(svc, user["id"], proj["id"])
        lst = (await c.post("/api/rpc/projects/list", headers=H)).json()["result"]
        assert lst[0]["tasks_total"] == 3 and lst[0]["tasks_done"] == 3 and lst[0]["used_agents"] == ["genel"]
        # orkestratör oturumu normal oturum listesinde görünmez
        sess = (await c.post("/api/rpc/sessions/list", headers=H)).json()["result"]
        assert all(s["origin"] != "project" for s in sess)
        r = await c.post("/api/rpc/projects/task", headers=H, json={"args": {"project_id": proj["id"], "key": "a"}})
        assert r.json()["result"]["result"] == "sonuç-a"
        # başlamış/biten projede kötü istek
        r = await c.post("/api/rpc/projects/create", headers=H, json={"args": {"name": "x", "prompt": "y", "mode": "kötü"}})
        assert r.status_code == 400
    async with client(root) as c2:
        await c2.post("/auth/login", json={"username": "mehmet", "password": "parola1234"})
        for method, args in [("get", {"project_id": proj["id"]}), ("start", {"project_id": proj["id"]}),
                             ("delete", {"project_id": proj["id"]}), ("cancel", {"project_id": proj["id"]})]:
            r = await c2.post(f"/api/rpc/projects/{method}", headers=H, json={"args": args})
            assert r.status_code == 400, method
        assert (await c2.post("/api/rpc/projects/list", headers=H)).json()["result"] == []
    async with client(root) as c:
        await login(c)
        assert (await c.post("/api/rpc/projects/delete", headers=H, json={"args": {"project_id": proj["id"]}})).json()["ok"]
        assert (await c.post("/api/rpc/projects/list", headers=H)).json()["result"] == []


async def test_orchestrator_without_tasks_is_done_and_followups_update_status(app, user, fake_llm):
    root, _ = app
    svc = root.services["projects"]
    # orkestratör görev açmadan işi kendisi bitirir: proje başarısız değil, tamam sayılır
    fake_llm.script = [{"content": "işi kendim yaptım"}]
    p = await svc.create(user["id"], name_="Tek", prompt="kısa iş", model=None, mode="auto", max_parallel=1, agents=None)
    await svc.start(user["id"], p["id"])
    done = await wait_status(svc, user["id"], p["id"])
    assert done["status"] == "done" and done["summary"] == "işi kendim yaptım"
    orch = root.services["agents"].get(done["orchestrator_sid"])
    # sonradan sohbetten gelen tur, proje durumunu yeniden hesaplar
    await root.services["db"].execute("UPDATE projects SET status='failed' WHERE id=?", (p["id"],))
    fake_llm.script = [{"content": "düzelttim"}]
    assert (await orch.run("tekrar dene", timeout=10))["status"] == "stop"
    p2 = await svc.row(user["id"], p["id"])
    assert p2["status"] == "done" and p2["summary"] == "düzelttim"
    # sonradan gelen turda project_finish kararı esas alınır
    fake_llm.script = [tc("project_finish", summary="olmadı", status="failed"), {"content": "kaydettim"}]
    await orch.run("bitir", timeout=10)
    p3 = await svc.row(user["id"], p["id"])
    assert p3["status"] == "failed" and p3["summary"] == "olmadı"
    ops = [e["data"] for e in (await svc.get(user["id"], p["id"]))["events"] if e["kind"] == "project"]
    assert ops[-1] == {"op": "failed", "error": None, "followup": True}


async def test_agent_whitelist(app, user, fake_llm):
    root, _ = app
    sub = root.services["subagents"]
    await sub.save(user["id"], name="yazar", description="metin yazar", instructions="yaz")
    await sub.save(user["id"], name="denetci", description="denetler", instructions="denetle")
    batch = [[{"key": "w", "title": "Yaz", "description": "d", "agent": "yazar"}]]
    svc, pid, p = await run_project(root, user, fake_llm, batch, agents=["yazar"])
    assert p["status"] == "done"
    assert (await svc.get(user["id"], pid))["tasks"][0]["agent"] == "yazar"
    # denetci beyaz listede değil
    batch2 = [[{"key": "w", "title": "Yaz", "description": "d", "agent": "denetci"}]]
    mark = len(fake_llm.requests)
    svc, pid, p = await run_project(root, user, fake_llm, batch2, agents=["yazar"])
    sid = p["orchestrator_sid"]
    orch = root.services["agents"].get(sid)
    first_result = next(e["data"]["content"] for e in orch.session.events if e["type"] == "tool/result")
    assert "kullanılabilir bir ajan değil" in first_result
    sysmsg = fake_llm.requests[mark]["messages"][0]["content"]
    assert "yazar: metin yazar" in sysmsg and "denetci" not in sysmsg
