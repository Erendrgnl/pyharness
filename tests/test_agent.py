"""Ajan döngüsü, araçlar, onay, subagent, zamanlayıcı, eklenti yöneticisi, terminal."""
from __future__ import annotations

import asyncio

from conftest import make_link
from fake_llm import call, text


async def test_agent_tool_loop_writes_file(app, user, fake_llm):
    root, _ = app
    fake_llm.script = [call("write_file", path="notlar/a.txt", content="merhaba"), text("Dosyayı yazdım.")]
    agents = root.services["agents"]
    agent = await agents.create(user["id"], origin="web", mode="auto")
    res = await agent.run("a.txt yaz", timeout=10)
    assert res["status"] == "stop"
    assert res["output"] == "Dosyayı yazdım."
    assert (agent.workspace / "notlar" / "a.txt").read_text(encoding="utf-8") == "merhaba"
    types_ = [e["type"] for e in agent.session.events]
    assert types_ == ["turn/start", "user/message", "system/message", "assistant/message",
                      "tool/result", "assistant/message", "turn/end"]
    # ikinci istek araç sonucunu geçmişte görmeli; API anahtarı başlıkta gitmeli
    second = fake_llm.requests[1]["messages"]
    assert second[0]["role"] == "system"
    assert second[-1]["role"] == "tool" and "yazıldı" in second[-1]["content"]
    assert fake_llm.auth_headers[0] == "Bearer test-secret-key"
    assert any(t["function"]["name"] == "bash" for t in fake_llm.requests[0]["tools"])


async def test_path_escape_is_rejected(app, user, fake_llm):
    root, _ = app
    fake_llm.script = [call("read_file", path="../../etc/passwd"), text("olmadı")]
    agent = await root.services["agents"].create(user["id"], mode="auto")
    await agent.run("oku", timeout=10)
    result = next(e for e in agent.session.events if e["type"] == "tool/result")
    assert result["data"]["is_error"] and "AccessDenied" in result["data"]["content"]


async def test_read_only_mode_hides_and_denies_writes(app, user, fake_llm):
    root, _ = app
    fake_llm.script = [call("bash", command="touch x"), text("anlaşıldı")]
    agent = await root.services["agents"].create(user["id"], mode="read-only")
    await agent.run("dene", timeout=10)
    offered = {t["function"]["name"] for t in fake_llm.requests[0]["tools"]}
    assert {"read_file", "grep"} <= offered                                   # okuma araçları görünür
    assert not offered & {"bash", "write_file", "edit_file", "save_subagent"}   # yazanlar hiç gösterilmez
    assert "read-only" in fake_llm.requests[0]["messages"][0]["content"]       # mod sistem promptunda
    result = next(e for e in agent.session.events if e["type"] == "tool/result")
    assert result["data"]["is_error"] and "Bilinmeyen araç" in result["data"]["content"]   # uydurma çağrı da çalışmaz
    assert not (agent.workspace / "x").exists()


async def test_mode_changes_tool_list_and_prompt(app, user, fake_llm):
    root, _ = app
    agent = await root.services["agents"].create(user["id"], mode="auto")
    await agent.run("a", timeout=10)
    assert "bash" in {t["function"]["name"] for t in fake_llm.requests[-1]["tools"]}
    assert "auto: araçlar onaysız" in fake_llm.requests[-1]["messages"][0]["content"]
    await root.services["sessions"].update(agent.session, mode="ask")
    await agent.run("b", timeout=10)
    assert "bash" in {t["function"]["name"] for t in fake_llm.requests[-1]["tools"]}     # ask: görünür, onay ister
    assert "ask: " in fake_llm.requests[-1]["messages"][0]["content"] and "tekrar deneme" in fake_llm.requests[-1]["messages"][0]["content"]
    await root.services["sessions"].update(agent.session, mode="read-only")
    await agent.run("c", timeout=10)
    assert "bash" not in {t["function"]["name"] for t in fake_llm.requests[-1]["tools"]}


async def test_ask_mode_waits_for_approval(app, user, fake_llm):
    root, _ = app
    fake_llm.script = [call("bash", command="echo onaylandi"), text("bitti")]
    approvals = []
    root.events.add("approval/request", lambda p: approvals.append(p))
    agent = await root.services["agents"].create(user["id"], origin="web", mode="ask")
    agent.followup("çalıştır")
    for _ in range(100):
        if approvals:
            break
        await asyncio.sleep(0.02)
    assert approvals and approvals[0]["kind"] == "tool" and approvals[0]["title"] == "Araç: bash"
    assert root.services["approval"].answer(approvals[0]["id"], user["id"], "allow")
    await agent.wait_idle(10)
    result = next(e for e in agent.session.events if e["type"] == "tool/result")
    assert "onaylandi" in result["data"]["content"]


async def test_session_reasoning_effort_overrides_provider_default(app, user, fake_llm):
    root, _ = app
    agent = await root.services["agents"].create(user["id"], mode="auto")
    await agent.run("a", timeout=10)
    assert "reasoning_effort" not in fake_llm.requests[-1] or fake_llm.requests[-1]["reasoning_effort"] != "high"
    await root.services["sessions"].update(agent.session, effort="high")
    await agent.run("b", timeout=10)
    assert fake_llm.requests[-1]["reasoning_effort"] == "high"
    child = await root.services["agents"].create(user["id"], parent=agent)
    assert child.effort == "high"
    await root.services["sessions"].update(agent.session, effort=None)
    await agent.run("c", timeout=10)
    assert fake_llm.requests[-1].get("reasoning_effort") != "high"


async def test_cancel_repairs_history(app, user, fake_llm):
    root, _ = app
    fake_llm.script = [call("bash", command="sleep 30")]
    agent = await root.services["agents"].create(user["id"], mode="auto")
    agent.followup("uzun iş")
    for _ in range(200):
        if agent.session.last("assistant/message"):
            break
        await asyncio.sleep(0.02)
    await asyncio.sleep(0.2)
    await agent.cancel()
    assert agent.status == "idle"
    ends = [e for e in agent.session.events if e["type"] == "turn/end"]
    assert ends[-1]["data"]["reason"] == "cancelled"
    msgs = agent.session.derive_messages()
    assert msgs[-1]["role"] == "tool" and "iptal" in msgs[-1]["content"]


async def test_subagents_run_in_parallel(app, user, fake_llm):
    root, _ = app

    def responder(body):
        last = body["messages"][-1]
        if last["role"] == "user" and "alt ajansın" in str(last["content"]):
            return text("alt sonuç: " + last["content"].split("Görev:\n")[1])
        if last["role"] == "tool":
            return text("özet hazır")
        return call("spawn_agents", tasks=[{"task": "A işi"}, {"task": "B işi"}])

    fake_llm.script = [responder] * 4
    agent = await root.services["agents"].create(user["id"], mode="auto")
    res = await agent.run("böl ve yönet", timeout=10)
    assert res["output"] == "özet hazır"
    tool_res = next(e for e in agent.session.events if e["type"] == "tool/result")["data"]["content"]
    assert "alt sonuç: A işi" in tool_res and "alt sonuç: B işi" in tool_res
    children = await root.services["sessions"].children(agent.id)
    assert len(children) == 2


async def test_scheduler_run_now(app, user, fake_llm):
    root, _ = app
    fake_llm.script = [text("sabah özeti")]
    sched = root.services["scheduler"]
    row = await sched.create(user["id"], name="özet", prompt="özetle", cron="0 9 * * *")
    assert row["next_run"] is not None
    sid = await sched.run_now(row["id"], user["id"])
    agent = root.services["agents"].get(sid)
    await asyncio.sleep(0.05)
    await agent.wait_idle(10)
    await asyncio.sleep(0.05)
    row = await sched.get(row["id"])
    assert row["last_status"] == "stop"
    assert agent.session.final_text() == "sabah özeti"
    assert agent.interactive is False


async def test_plugin_toggle_live(app, user):
    root, loader = app
    pm = root.services["plugin_manager"]
    assert root.services["tools"].get("schedule_create") is not None
    await pm.set_plugin_enabled("scheduler", False)
    assert "scheduler" not in root.services
    assert root.services["tools"].get("schedule_create") is None
    await pm.set_plugin_enabled("scheduler", True)
    assert root.services["tools"].get("schedule_create") is not None
    try:
        await pm.set_plugin_enabled("approval", False)
        raise AssertionError("korunan eklenti kapanmamalı")
    except PermissionError:
        pass


async def _wait_approval(root, approvals, n=1):
    for _ in range(200):
        if len(approvals) >= n:
            return approvals[n - 1]
        await asyncio.sleep(0.02)
    raise AssertionError("onay isteği gelmedi")


async def test_outside_access_needs_approval(app, user, fake_llm, tmp_path):
    root, _ = app
    proje = tmp_path / "baska" / "proje"
    proje.mkdir(parents=True)
    (proje / "main.py").write_text("print('eski')\n", encoding="utf-8")
    approvals = []
    root.events.add("approval/request", lambda p: approvals.append(p))
    approval = root.services["approval"]

    # 1) okuma: "sadece bu işlem"
    fake_llm.script = [call("read_file", path=str(proje / "main.py")), text("okudum")]
    agent = await root.services["agents"].create(user["id"], origin="web", mode="auto")
    agent.followup("oku")
    req = await _wait_approval(root, approvals, 1)
    assert req["kind"] == "access" and req["detail"]["erişim"] == "okuma"
    assert {c["id"] for c in req["choices"]} >= {"once", "path", "parent", "deny"}
    approval.answer(req["id"], user["id"], "once")
    await agent.wait_idle(5)
    res = [e for e in agent.session.events if e["type"] == "tool/result"][-1]["data"]
    assert "eski" in res["content"] and "sadece bu işlem" in res["meta"]["access"][0]
    assert agent.grants == []

    # 2) yazma: klasöre oturum boyunca izin → ikinci yazma tekrar sormaz
    fake_llm.script = [call("edit_file", path=str(proje / "main.py"), old_text="eski", new_text="yeni"),
                       call("write_file", path=str(proje / "yeni.py"), content="x"), text("tamam")]
    agent.followup("düzenle")
    req = await _wait_approval(root, approvals, 2)
    assert req["detail"]["erişim"] == "yazma"
    approval.answer(req["id"], user["id"], "parent")
    await agent.wait_idle(5)
    assert len(approvals) == 2
    assert (proje / "main.py").read_text(encoding="utf-8") == "print('yeni')\n" and (proje / "yeni.py").exists()
    assert agent.grants == [{"path": str(proje), "write": True}]
    assert any(e["type"] == "access/grant" for e in agent.session.events)
    sysmsg = agent.session.last("system/message")["data"]["content"]
    assert str(proje) in sysmsg  # izin modele bildirildi

    # 3) sembolik bağlantıyla izinli klasörden dışarı kaçış engellenir
    gizli = tmp_path / "gizli"
    gizli.mkdir()
    (gizli / "s.txt").write_text("sır", encoding="utf-8")
    make_link(proje / "kacis", gizli)
    fake_llm.script = [call("read_file", path=str(proje / "kacis" / "s.txt")), text("x")]
    agent.followup("kaç")
    req = await _wait_approval(root, approvals, 3)
    assert req["detail"]["yol"] == str(gizli / "s.txt")  # gerçek yol gösterilir
    approval.answer(req["id"], user["id"], "deny")
    await agent.wait_idle(5)
    res = [e for e in agent.session.events if e["type"] == "tool/result"][-1]["data"]
    assert res["is_error"] and "reddetti" in res["content"]

    # 4) harness veri dizini asla açılmaz, sorulmaz bile
    fake_llm.script = [call("read_file", path=str(root.data_dir / "config.yaml")), text("x")]
    agent.followup("config")
    await agent.wait_idle(5)
    res = [e for e in agent.session.events if e["type"] == "tool/result"][-1]["data"]
    assert res["is_error"] and "veri dizini" in res["content"] and len(approvals) == 3
    try:
        await root.services["access"].grant(agent, str(root.data_dir.parent), True, by="test")
        raise AssertionError("veri dizinini kapsayan izin verilmemeli")
    except PermissionError:
        pass


async def test_noninteractive_session_cannot_reach_outside(app, user, fake_llm, tmp_path):
    root, _ = app
    (tmp_path / "x.txt").write_text("1", encoding="utf-8")
    fake_llm.script = [call("read_file", path=str(tmp_path / "x.txt")), text("x")]
    agent = await root.services["agents"].create(user["id"], origin="api", mode="auto")
    await agent.run("oku", timeout=5)
    res = next(e for e in agent.session.events if e["type"] == "tool/result")["data"]
    assert res["is_error"] and "etkileşimsiz" in res["content"]


async def test_defined_subagent_profile(app, user, fake_llm):
    root, _ = app
    subs = root.services["subagents"]
    await subs.save(user["id"], name="inceleyici", description="Kod incelemesi yapar",
                    instructions="Sadece oku, değiştirme. Bulguları madde madde yaz.", tools=["read_file", "grep"])
    seen = {}

    def responder(body):
        sysmsg = body["messages"][0]["content"]
        last = body["messages"][-1]
        if "Rolün: inceleyici" in sysmsg:
            seen["child_tools"] = sorted(t["function"]["name"] for t in body.get("tools", []))
            return text("inceleme: sorun yok")
        if last["role"] == "tool":
            return text("özet: " + last["content"][-30:])
        seen["parent_sys"] = sysmsg
        return call("spawn_agents", tasks=[{"task": "main.py'yi incele", "agent": "inceleyici"}])

    fake_llm.script = [responder] * 3
    agent = await root.services["agents"].create(user["id"], mode="auto")
    res = await agent.run("incelet", timeout=10)
    assert "inceleyici: Kod incelemesi yapar" in seen["parent_sys"]
    assert seen["child_tools"] == ["grep", "read_file"]
    assert "sorun yok" in res["output"]
    child = (await root.services["sessions"].children(agent.id))[0]
    assert child["profile"] == "inceleyici"
    try:
        await subs.save(user["id"], name="Kötü Ad", description="x", instructions="y")
        raise AssertionError("geçersiz ad kabul edilmemeli")
    except ValueError:
        pass


async def test_profile_update_reaches_open_sessions(app, user):
    root, _ = app
    subs, agents, sp = root.services["subagents"], root.services["agents"], root.services["system_prompt"]
    await subs.save(user["id"], name="inceleyici", description="Kod inceler", instructions="eski kural",
                    tools=["read_file", "grep", "list_dir"])
    parent = await agents.create(user["id"], mode="auto")
    parent.allowed_tools = {"read_file", "grep", "list_dir", "write_file"}
    child = await agents.create(user["id"], origin="subagent", parent=parent, profile="inceleyici")
    grandchild = await agents.create(user["id"], origin="subagent", parent=child)        # profilsiz: ebeveynden alır
    grandchild.allowed_tools = child.allowed_tools
    task = await agents.create(user["id"], origin="subagent", parent=parent, profile="inceleyici")
    task.inherit_tool_limit = False                                                       # proje görevi gibi
    assert "eski kural" in sp.assemble(child)

    await subs.save(user["id"], name="inceleyici", description="Kod inceler", instructions="yeni kural",
                    tools=["read_file", "write_file", "bash"])
    assert "yeni kural" in sp.assemble(child) and "eski kural" not in sp.assemble(child)
    assert child.allowed_tools == {"read_file", "write_file"}             # ebeveynin listesiyle kesişir
    assert grandchild.allowed_tools == {"read_file", "write_file"}
    assert task.allowed_tools == {"read_file", "write_file", "bash"}      # proje görevi: ebeveyn sınırı yok

    await subs.save(user["id"], name="inceleyici", description="Kod inceler", instructions="yeni kural", tools=None)
    assert child.allowed_tools == parent.allowed_tools and task.allowed_tools is None

    await subs.delete(user["id"], "inceleyici")                           # silinen profil: son hâli korunur
    assert child.profile["instructions"] == "yeni kural"


async def test_scheduler_validation_and_timezone(app, user):
    root, _ = app
    sched = root.services["scheduler"]
    import pytest
    with pytest.raises(ValueError, match="cron ifadesi ya da"):
        await sched.create(user["id"], name="a", prompt="b")
    with pytest.raises(ValueError, match="5 alandan"):
        await sched.create(user["id"], name="a", prompt="b", cron="0 9 * *")
    row = await sched.create(user["id"], name="a", prompt="b", cron="0 9 * * *")
    import datetime as dt
    from zoneinfo import ZoneInfo
    nxt = dt.datetime.fromtimestamp(row["next_run"], ZoneInfo("Europe/Istanbul"))
    assert (nxt.hour, nxt.minute) == (9, 0)
