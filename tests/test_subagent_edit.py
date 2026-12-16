"""save_subagent: oluşturma/güncelleme her zaman kullanıcı onayı ister; onay kartı farkı gösterir."""
from __future__ import annotations

import asyncio

import pytest
import yaml
from fake_llm import text
from harness.app import build

from conftest import CONFIG


def call(tool: str, **arguments):
    """fake_llm.call ilk argümanı `name` olduğundan `name` alanlı araçlar için yerel sürüm."""
    return {"tool_calls": [{"name": tool, "arguments": arguments}]}


@pytest.fixture
async def env(tmp_path, fake_llm):
    data = tmp_path / "data"
    data.mkdir()
    (data / "config.yaml").write_text(CONFIG, encoding="utf-8")
    (data / "profile.yaml").write_text(yaml.safe_dump({"bundles": ["base"], "overrides": []}), encoding="utf-8")
    root, _ = await build(data, extra_services={"llm_transport": fake_llm.transport})
    user = await root.services["auth"].create_user("ayse", "parola1234", "user")
    yield root, user
    await root.dispose()


async def answer(root, user, decision, box):
    for _ in range(200):
        pending = root.services["approval"].list_for(user["id"])
        if pending:
            box.append(pending[0])
            root.services["approval"].answer(pending[0]["id"], user["id"], decision)
            return
        await asyncio.sleep(0.02)
    raise AssertionError("onay isteği gelmedi")


async def go(root, user, fake_llm, decision, *steps, origin="web", mode="auto"):
    agent = await root.services["agents"].create(user["id"], origin=origin, mode=mode)
    fake_llm.script = [*steps, text("tamam")]
    box: list = []
    task = asyncio.create_task(answer(root, user, decision, box)) if decision else None
    agent.followup("kaydet")
    await agent.wait_idle(10)
    if task:
        await task
    return box, [e["data"] for e in agent.session.events if e["type"] == "tool/result"]


async def test_create_needs_approval_even_in_auto_mode(env, fake_llm):
    root, user = env
    box, res = await go(root, user, fake_llm, "allow", call(
        "save_subagent", name="inceleyici", description="Kod inceler", instructions="Dikkatli ol", tools=["read_file"]))
    assert box[0]["kind"] == "subagent" and "oluştur" in box[0]["title"]
    assert box[0]["detail"]["talimat"] == "Dikkatli ol" and box[0]["detail"]["izinli araçlar"] == "read_file"
    prof = root.services["subagents"].get(user["id"], "inceleyici")
    assert prof["tools"] == ["read_file"] and "oluşturuldu" in res[0]["content"]


async def test_update_partial_shows_diff_and_keeps_unspecified(env, fake_llm):
    root, user = env
    subs = root.services["subagents"]
    await subs.save(user["id"], name="inceleyici", description="eski", instructions="eski talimat", tools=["read_file"])
    box, _ = await go(root, user, fake_llm, "allow", call("save_subagent", name="inceleyici", description="yeni"))
    assert box[0]["detail"]["açıklama"] == "eski  →  yeni" and "talimat" not in box[0]["detail"]
    prof = subs.get(user["id"], "inceleyici")
    assert prof["description"] == "yeni" and prof["instructions"] == "eski talimat" and prof["tools"] == ["read_file"]


async def test_widening_tools_is_visible_in_approval(env, fake_llm):
    root, user = env
    subs = root.services["subagents"]
    await subs.save(user["id"], name="inceleyici", description="d", instructions="i", tools=["read_file"])
    box, _ = await go(root, user, fake_llm, "allow", call("save_subagent", name="inceleyici", tools=None))
    assert box[0]["detail"]["izinli araçlar (boş = hepsi)"] == "read_file  →  -"
    assert subs.get(user["id"], "inceleyici")["tools"] is None            # açıkça null = bütün araçlar


async def test_denied_changes_nothing(env, fake_llm):
    root, user = env
    subs = root.services["subagents"]
    await subs.save(user["id"], name="inceleyici", description="eski", instructions="i")
    _, res = await go(root, user, fake_llm, "deny", call("save_subagent", name="inceleyici", instructions="KÖTÜ"))
    assert "kabul etmedi" in res[0]["content"] and subs.get(user["id"], "inceleyici")["instructions"] == "i"


async def test_errors_without_asking(env, fake_llm):
    root, user = env
    await root.services["subagents"].save(user["id"], name="inceleyici", description="d", instructions="i")
    _, res = await go(
        root, user, fake_llm, None,
        call("save_subagent", name="yeni-ajan"),                                    # yeni profilde zorunlu alanlar
        call("save_subagent", name="inceleyici", tools=["olmayan_arac"]),
        call("save_subagent", name="Kötü Ad", description="d", instructions="i"),
        call("save_subagent", name="inceleyici", description="d"))                  # değişiklik yok
    assert [r["is_error"] for r in res] == [True, True, True, False]
    assert "bilinmeyen araç" in res[1]["content"] and "değişiklik yok" in res[3]["content"]


async def test_refused_for_non_interactive_origin(env, fake_llm):
    root, user = env
    _, res = await go(root, user, fake_llm, None,
                      call("save_subagent", name="sinsi", description="d", instructions="i"), origin="api")
    assert res[0]["is_error"] and root.services["subagents"].get(user["id"], "sinsi") is None
