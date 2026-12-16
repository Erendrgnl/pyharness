"""Alt ajana devam: aynı oturum, önceki bağlam korunur; başkasının/çalışan alt ajanına izin yok."""
from __future__ import annotations

import asyncio
import re

import pytest
from fake_llm import call, text


def child_of(body):
    return "alt ajansın" in str(body["messages"][1]["content"]) if len(body["messages"]) > 1 else False


async def parent(root, user):
    return await root.services["agents"].create(user["id"], mode="auto")


def contents(req):
    return [str(m.get("content")) for m in req["messages"]]


async def test_resume_keeps_context_and_creates_no_new_session(app, user, fake_llm):
    root, _ = app
    subs, p = root.services["subagents"], await parent(root, user)
    fake_llm.script = [text("ilk cevap: 42"), text("ikinci cevap")]
    first = await subs.spawn(p, "A işini yap", timeout=10)
    second = await subs.spawn(p, "Peki neden 42?", session=first["session_id"], timeout=10)
    assert second["session_id"] == first["session_id"] and second["output"] == "ikinci cevap"
    assert len(await root.services["sessions"].children(p.id)) == 1               # yeni alt ajan açılmadı
    msgs = contents(fake_llm.requests[-1])
    assert any("A işini yap" in m for m in msgs) and any("ilk cevap: 42" in m for m in msgs)   # önceki bağlam
    assert any("Peki neden 42?" in m and "devamı" in m for m in msgs)


async def test_resume_through_spawn_agents_tool(app, user, fake_llm):
    root, _ = app
    seen = {"calls": 0}

    def parent_step(body):
        last = body["messages"][-1]
        if last["role"] == "tool":
            sid = re.search(r"\(oturum ([0-9a-f]{16})\)", last["content"]).group(1)
            seen["calls"] += 1
            if seen["calls"] == 1:
                return call("spawn_agents", tasks=[{"task": "ek soru", "session": sid}])
            seen["final"] = last["content"]
            return text("bitti")
        return call("spawn_agents", tasks=[{"task": "ilk iş"}])

    def responder(body):
        return text("alt: " + str(body["messages"][-1]["content"])[-12:]) if child_of(body) else parent_step(body)

    fake_llm.script = [responder] * 6
    p = await parent(root, user)
    res = await p.run("başla", timeout=10)
    assert res["output"] == "bitti" and "[devam]" in seen["final"] and "alt: " in seen["final"]
    assert len(await root.services["sessions"].children(p.id)) == 1


async def test_resume_rebuilds_agent_from_log_after_eviction(app, user, fake_llm):
    root, _ = app
    subs, agents, p = root.services["subagents"], root.services["agents"], await parent(root, user)
    fake_llm.script = [text("hatırlanacak sonuç"), text("tamam")]
    first = await subs.spawn(p, "ilk görev", timeout=10)
    agents.agents.pop(first["session_id"])                                         # bellekten düşür
    second = await subs.spawn(p, "devam", session=first["session_id"], timeout=10)
    assert second["output"] == "tamam"
    assert any("hatırlanacak sonuç" in m for m in contents(fake_llm.requests[-1]))   # günlükten geri kuruldu


async def test_profile_and_tool_limits_are_kept_on_resume(app, user, fake_llm):
    root, _ = app
    subs, p = root.services["subagents"], await parent(root, user)
    await subs.save(user["id"], name="inceleyici", description="d", instructions="Rolün: inceleyici", tools=["read_file"])
    fake_llm.script = [text("bir"), text("iki")]
    first = await subs.spawn(p, "incele", profile="inceleyici", timeout=10)
    second = await subs.spawn(p, "tekrar", session=first["session_id"], timeout=10)
    assert second["profile"] == "inceleyici"
    assert [t["function"]["name"] for t in fake_llm.requests[-1]["tools"]] == ["read_file"]
    assert "Rolün: inceleyici" in contents(fake_llm.requests[-1])[0]


async def test_cannot_mix_session_and_profile(app, user, fake_llm):
    root, _ = app
    subs, p = root.services["subagents"], await parent(root, user)
    fake_llm.script = [text("x")]
    first = await subs.spawn(p, "a", timeout=10)
    with pytest.raises(ValueError, match="birlikte verilemez"):
        await subs.spawn(p, "b", session=first["session_id"], profile="x", timeout=10)


async def test_refuses_foreign_unknown_and_non_child_sessions(app, user, fake_llm):
    root, _ = app
    subs, agents = root.services["subagents"], root.services["agents"]
    mehmet = await root.services["auth"].create_user("mehmet", "parola1234", "user")
    p, other_parent, m_parent = await parent(root, user), await parent(root, user), await agents.create(mehmet["id"], mode="auto")
    fake_llm.script = [text("a"), text("b"), text("c")]
    mine = await subs.spawn(p, "benim", timeout=10)
    sibling = await subs.spawn(other_parent, "başka ebeveynin", timeout=10)
    foreign = await subs.spawn(m_parent, "mehmet'in", timeout=10)
    for sid in ("0" * 16, sibling["session_id"], foreign["session_id"], p.id):     # yok / başka ebeveyn / başka kullanıcı / ana oturum
        with pytest.raises(ValueError, match="bulunamadı"):
            await subs.spawn(p, "ele geçir", session=sid, timeout=10)
    assert not [r for r in fake_llm.requests if any("ele geçir" in m for m in contents(r))]
    assert (await subs.spawn(p, "meşru", session=mine["session_id"], timeout=10))["status"] == "stop"


async def test_running_child_and_concurrent_duplicate_resume_refused(app, user, fake_llm):
    root, _ = app
    subs, agents, p = root.services["subagents"], root.services["agents"], await parent(root, user)
    fake_llm.script = [text("ilk")]
    first = await subs.spawn(p, "a", timeout=10)
    sid = first["session_id"]
    fake_llm.script = [text("1"), text("2")]
    results = await asyncio.gather(subs.spawn(p, "x", session=sid, timeout=10), subs.spawn(p, "y", session=sid, timeout=10),
                                   return_exceptions=True)
    ok = [r for r in results if isinstance(r, dict)]
    bad = [r for r in results if isinstance(r, ValueError)]
    assert len(ok) == 1 and len(bad) == 1 and "çalışıyor" in str(bad[0])
    assert sid not in subs._resuming                                               # kilit temizlendi
    agents.agents[sid]._idle.clear()                                               # çalışıyormuş gibi
    with pytest.raises(ValueError, match="çalışıyor"):
        await subs.spawn(p, "z", session=sid, timeout=10)
    assert sid not in subs._resuming
