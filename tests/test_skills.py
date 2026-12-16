"""Kullanıcıya özel skill'ler: saklama, görünürlük, okuma, onay akışları, alt ajan, zip içe aktarma, RPC."""
from __future__ import annotations

import asyncio
import base64
import io
import json
import stat
import zipfile

import httpx
import pytest
import yaml
from fake_llm import call, text
from harness.app import build
from harness.plugins.skills import Config, build_skill_md, parse_skill_md, slugify

from conftest import CONFIG, POSIX_PERMS


async def make_app(tmp_path, fake_llm, skills_config=None):
    data = tmp_path / "data"
    data.mkdir()
    (data / "config.yaml").write_text(CONFIG, encoding="utf-8")
    (data / "profile.yaml").write_text(yaml.safe_dump({
        "bundles": ["base"], "overrides": [{"id": "skills", "config": skills_config or {}}]}), encoding="utf-8")
    root, _ = await build(data, extra_services={"llm_transport": fake_llm.transport})
    return root, data


async def new_user(root, name="ayse"):
    return await root.services["auth"].create_user(name, "parola1234", "user")


def skill(sid="kod", **extra):
    return {"id": sid, "description": "Kod incelerken kullan", "body": "# Adımlar\n1. Oku\n2. Yorumla", **extra}


def ids(root, agent):
    return {s.id for s in root.services["skills"].visible_skills(agent)}


@pytest.fixture
async def env(tmp_path, fake_llm):
    root, data = await make_app(tmp_path, fake_llm)
    user = await new_user(root)
    yield root, data, user
    await root.dispose()


def zip_b64(files: dict[str, str | bytes], symlink: str | None = None) -> str:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for n, c in files.items():
            z.writestr(n, c)
        if symlink:
            info = zipfile.ZipInfo(symlink)
            info.external_attr = (0o120777 << 16)
            z.writestr(info, "/etc/passwd")
    return base64.b64encode(buf.getvalue()).decode()


# ---------------------------------------------------------------- saklama
async def test_files_permissions_layout_and_roundtrip(env):
    root, data, user = env
    svc = root.services["skills"]
    uid = user["id"]
    await svc.save(uid, skill(files={"references/api.md": "API notları"}))
    d = data / "skills_users" / str(uid) / "kod"
    if POSIX_PERMS:
        assert stat.S_IMODE(d.parent.stat().st_mode) == 0o700 and stat.S_IMODE(d.stat().st_mode) == 0o700
        assert stat.S_IMODE((d / "SKILL.md").stat().st_mode) == 0o600
        assert stat.S_IMODE((d / "references" / "api.md").stat().st_mode) == 0o600
    meta, body = parse_skill_md((d / "SKILL.md").read_text(encoding="utf-8"))
    assert meta == {"name": "kod", "description": "Kod incelerken kullan"} and body.startswith("# Adımlar")
    got = svc.get(uid, "kod")
    assert got["contents"] == {"references/api.md": "API notları"} and got["enabled"] is True
    svc.store._cache.clear()                                   # diskten yeniden yükle
    assert svc.get(uid, "kod")["body"].endswith("2. Yorumla")


async def test_save_keeps_files_when_not_given_and_validates(env):
    root, _, user = env
    svc, uid = root.services["skills"], user["id"]
    await svc.save(uid, skill(files={"a.md": "x"}))
    await svc.save(uid, {"id": "kod", "description": "yeni", "body": "yeni içerik"})   # files verilmedi → korunur
    assert svc.get(uid, "kod")["contents"] == {"a.md": "x"}
    for bad, msg in [
        ({**skill(), "id": "Kötü Ad"}, "skill adı"),
        ({**skill(), "description": " "}, "açıklama"),
        ({**skill(), "body": ""}, "boş"),
        (skill(files={"../x.md": "z"}), "geçersiz dosya yolu"),
        (skill(files={"/etc/x.md": "z"}), "geçersiz dosya yolu"),
        (skill(files={"SKILL.md": "z"}), "ayrıca"),
        (skill(files={"run.exe": "z"}), "metin dosyaları"),
        (skill(files={"big.md": "x" * 100_001}), "KB"),
    ]:
        with pytest.raises(ValueError, match=msg):
            await svc.save(uid, bad)


async def test_per_user_limit(tmp_path, fake_llm):
    root, _ = await make_app(tmp_path, fake_llm, {"max_skills_per_user": 2})
    try:
        u = await new_user(root)
        svc = root.services["skills"]
        await svc.save(u["id"], skill("a"))
        await svc.save(u["id"], skill("b"))
        with pytest.raises(ValueError, match="en fazla 2"):
            await svc.save(u["id"], skill("c"))
        await svc.save(u["id"], skill("a", description="güncelleme"))          # var olan güncellenebilir
    finally:
        await root.dispose()


# ---------------------------------------------------------------- görünürlük
async def test_default_on_session_override_and_user_toggle(env):
    root, _, user = env
    svc, uid = root.services["skills"], user["id"]
    await svc.save(uid, skill())
    agent = await root.services["agents"].create(uid, mode="auto")
    assert ids(root, agent) == {"kod"}                               # kullanıcı düzeyinde açık → oturum devralır
    await svc.set_session(agent, "kod", False, by="kullanıcı")
    assert ids(root, agent) == set()                                  # oturumda kapatıldı
    await svc.set_enabled(uid, "kod", False)
    other = await root.services["agents"].create(uid, mode="auto")
    assert ids(root, other) == set()                                  # genel kapalı
    await svc.set_session(other, "kod", True, by="kullanıcı")
    assert ids(root, other) == {"kod"}                                # oturumda zorla açıldı
    third = await root.services["agents"].create(uid, mode="auto")
    assert ids(root, third) == set()                                  # başka oturumu etkilemez


async def test_override_persists_via_session_log(env):
    root, _, user = env
    svc, uid = root.services["skills"], user["id"]
    await svc.save(uid, skill())
    agent = await root.services["agents"].create(uid, mode="auto")
    await svc.set_session(agent, "kod", False, by="kullanıcı")
    svc.load(agent)                                                   # günlükten yeniden kur
    assert agent.skills_over == {"kod": False}
    await svc.set_session(agent, "kod", True, by="kullanıcı")
    svc.load(agent)
    assert agent.skills_over == {"kod": True}


async def test_noop_set_session_writes_no_event(env):
    root, _, user = env
    svc, uid = root.services["skills"], user["id"]
    await svc.save(uid, skill())
    agent = await root.services["agents"].create(uid, mode="auto")
    await svc.set_session(agent, "kod", True, by="kullanıcı")         # zaten açık
    assert not [e for e in agent.session.events if e["type"] == "skills/set"]


async def test_cross_user_isolation(env):
    root, data, ayse = env
    mehmet = await new_user(root, "mehmet")
    svc = root.services["skills"]
    await svc.save(ayse["id"], skill("gizli", description="ayşe'nin"))
    a = await root.services["agents"].create(ayse["id"], mode="auto")
    m = await root.services["agents"].create(mehmet["id"], mode="auto")
    assert ids(root, a) == {"gizli"} and ids(root, m) == set()
    assert svc.list_skills(mehmet["id"]) == []
    assert svc.can_use(m, ayse["id"], "gizli") is False               # sahte uid ile de olmaz
    assert (data / "skills_users" / str(mehmet["id"])).exists() is False


# ------------------------------------------------------- ajan: okuma ve prompt
async def test_agent_reads_skill_and_prompt_lists_it(env, fake_llm):
    root, _, user = env
    svc, uid = root.services["skills"], user["id"]
    await svc.save(uid, skill(files={"references/api.md": "API notları"}))
    await svc.save(uid, skill("kapali", description="kapalı skill"), enabled=False)
    agent = await root.services["agents"].create(uid, mode="auto")
    fake_llm.script = [call("skill_read", skill="kod"), call("skill_read", skill="kod", file="references/api.md"),
                       call("skill_read", skill="kapali"), call("skill_read", skill="kod", file="../x"), text("bitti")]
    res = await agent.run("dene", timeout=10)
    assert res["status"] == "stop"
    results = [e["data"] for e in agent.session.events if e["type"] == "tool/result"]
    assert "# Adımlar" in results[0]["content"] and "references/api.md" in results[0]["content"]
    assert results[1]["content"] == "API notları"
    assert results[2]["is_error"] and "açık böyle bir skill yok" in results[2]["content"]   # kapalı = okunamaz
    assert results[3]["is_error"]
    system = fake_llm.requests[0]["messages"][0]["content"]
    assert "- kod: Kod incelerken kullan" in system and "Adımlar" not in system          # yalnızca ad+açıklama
    assert "KAPALI skill'ler: kapali" in system and "request_skill" in system


async def test_skill_read_cannot_read_other_users_skill(env, fake_llm):
    root, _, ayse = env
    mehmet = await new_user(root, "mehmet")
    await root.services["skills"].save(ayse["id"], skill("gizli"))
    agent = await root.services["agents"].create(mehmet["id"], mode="auto")
    fake_llm.script = [call("skill_read", skill="gizli"), text("bitti")]
    await agent.run("dene", timeout=10)
    r = next(e["data"] for e in agent.session.events if e["type"] == "tool/result")
    assert r["is_error"] and "Adımlar" not in r["content"]


async def test_prompt_caps_listing(tmp_path, fake_llm):
    root, _ = await make_app(tmp_path, fake_llm, {"max_listed": 2})
    try:
        u = await new_user(root)
        for n in "abcd":
            await root.services["skills"].save(u["id"], skill(n))
        agent = await root.services["agents"].create(u["id"], mode="auto")
        await agent.run("x", timeout=10)
        system = fake_llm.requests[0]["messages"][0]["content"]
        assert "- a:" in system and "- b:" in system and "- c:" not in system and "2 skill daha" in system
    finally:
        await root.dispose()


# ---------------------------------------------------------------- alt ajan
async def test_subagent_needs_profile_listing_and_parent_access(env):
    root, _, user = env
    svc, uid = root.services["skills"], user["id"]
    await svc.save(uid, skill())
    for n in ("inceleyici", "yazici"):
        await root.services["subagents"].save(uid, name=n, description="d", instructions="i", tools=None)
    agents = root.services["agents"]
    parent = await agents.create(uid, mode="auto")
    svc.set_profile(uid, "inceleyici", ["kod"])
    listed = await agents.create(uid, origin="parent", parent=parent, profile="inceleyici")
    unlisted = await agents.create(uid, origin="parent", parent=parent, profile="yazici")
    plain = await agents.create(uid, origin="parent", parent=parent)
    assert ids(root, parent) == {"kod"} and ids(root, listed) == {"kod"}
    assert ids(root, unlisted) == set() and ids(root, plain) == set()    # varsayılan: alt ajan görmez
    await svc.set_session(parent, "kod", False, by="kullanıcı")
    assert ids(root, parent) == set() and ids(root, listed) == {"kod"}    # profil izni oturumdan bağımsız, kalıcıdır
    await svc.set_enabled(uid, "kod", False)
    assert ids(root, listed) == set()                                     # genel anahtar ana şalter: kapalıysa profil de işlemez
    with pytest.raises(ValueError, match="skill yok"):
        svc.set_profile(uid, "inceleyici", ["yok"])


async def test_remove_prunes_profiles_state_and_overrides(env):
    root, data, user = env
    svc, uid = root.services["skills"], user["id"]
    await svc.save(uid, skill())
    await root.services["subagents"].save(uid, name="inceleyici", description="d", instructions="i", tools=None)
    svc.set_profile(uid, "inceleyici", ["kod"])
    agent = await root.services["agents"].create(uid, mode="auto")
    await svc.set_session(agent, "kod", False, by="kullanıcı")
    await svc.remove(uid, "kod")
    assert svc.store.profiles(uid) == {} and agent.skills_over == {}
    assert not (data / "skills_users" / str(uid) / "kod").exists()
    state = json.loads((data / "skills_users" / str(uid) / "_state.json").read_text(encoding="utf-8"))
    assert state == {"enabled": {}, "profiles": {}}
    with pytest.raises(ValueError, match="skill yok"):
        await svc.remove(uid, "kod")


# ---------------------------------------------------------------- onay akışları
async def answer_next(root, user, decision, box):
    for _ in range(200):
        pending = root.services["approval"].list_for(user["id"])
        if pending:
            box.append(pending[0])
            root.services["approval"].answer(pending[0]["id"], user["id"], decision)
            return
        await asyncio.sleep(0.02)
    raise AssertionError("onay isteği gelmedi")


async def test_request_skill_approve_and_deny(env, fake_llm):
    root, _, user = env
    svc, uid = root.services["skills"], user["id"]
    await svc.save(uid, skill(), enabled=False)
    for decision, expected in (("deny", set()), ("allow", {"kod"})):
        agent = await root.services["agents"].create(uid, origin="web", mode="ask")
        fake_llm.script = [call("request_skill", skill="kod", reason="gerek"), text("tamam")]
        box: list = []
        task = asyncio.create_task(answer_next(root, user, decision, box))
        agent.followup("skill aç")
        await agent.wait_idle(10)
        await task
        assert box[0]["kind"] == "skill" and box[0]["detail"]["gerekçe"] == "gerek"
        assert ids(root, agent) == expected


async def test_request_skill_refused_for_non_interactive_and_subagent(env, fake_llm):
    root, _, user = env
    uid = user["id"]
    await root.services["skills"].save(uid, skill(), enabled=False)
    agent = await root.services["agents"].create(uid, origin="api", mode="auto")
    fake_llm.script = [call("request_skill", skill="kod"), text("x")]
    await agent.run("dene", timeout=10)
    r = next(e["data"] for e in agent.session.events if e["type"] == "tool/result")
    assert r["is_error"] and "isteyemez" in r["content"]
    assert ids(root, agent) == set()


async def test_propose_skill_shows_full_content_and_saves_disabled(env, fake_llm):
    root, _, user = env
    svc, uid = root.services["skills"], user["id"]
    agent = await root.services["agents"].create(uid, origin="web", mode="ask")
    fake_llm.script = [call("propose_skill", id="yeni", description="Yeni skill", body="TALİMAT METNİ", reason="lazım"),
                       text("tamam")]
    box: list = []
    task = asyncio.create_task(answer_next(root, user, "allow", box))
    agent.followup("skill öner")
    await agent.wait_idle(10)
    await task
    assert box[0]["detail"]["içerik"] == "TALİMAT METNİ"                 # kullanıcı tam içeriği görür
    assert svc.get(uid, "yeni")["enabled"] is False
    assert ids(root, agent) == set()                                      # kayıt açmaz
    # var olanın üzerine yazılamaz
    fake_llm.script = [call("propose_skill", id="yeni", description="d", body="b"), text("x")]
    agent2 = await root.services["agents"].create(uid, origin="web", mode="ask")
    agent2.followup("tekrar")
    await agent2.wait_idle(10)
    r = next(e["data"] for e in agent2.session.events if e["type"] == "tool/result")
    assert r["is_error"] and "zaten tanımlı" in r["content"]
    assert svc.get(uid, "yeni")["body"] == "TALİMAT METNİ"


async def test_propose_skill_denied_saves_nothing(env, fake_llm):
    root, _, user = env
    agent = await root.services["agents"].create(user["id"], origin="web", mode="ask")
    fake_llm.script = [call("propose_skill", id="yeni", description="d", body="b"), text("tamam")]
    box: list = []
    task = asyncio.create_task(answer_next(root, user, "deny", box))
    agent.followup("öner")
    await agent.wait_idle(10)
    await task
    assert root.services["skills"].list_skills(user["id"]) == []


# ---------------------------------------------------------------- zip
async def test_import_zip_with_top_folder_and_skips(env):
    root, _, user = env
    svc, uid = root.services["skills"], user["id"]
    md = build_skill_md("pdf-oku", "PDF okurken kullan", "Talimat")
    res = await svc.import_zip(uid, zip_b64({
        "Pdf Oku/SKILL.md": md, "Pdf Oku/references/form.md": "form", "Pdf Oku/logo.png": b"\x89PNG",
        "Pdf Oku/big.md": "x" * 100_001, "__MACOSX/x": "z", "Pdf Oku/.DS_Store": "z"}))
    assert res["id"] == "pdf-oku" and res["files"] == ["references/form.md"]
    assert sorted(res["skipped"]) == ["big.md", "logo.png"]
    assert svc.get(uid, "pdf-oku")["description"] == "PDF okurken kullan"
    with pytest.raises(ValueError, match="zaten tanımlı"):
        await svc.import_zip(uid, zip_b64({"SKILL.md": md}))


async def test_import_zip_rejects_bad_archives(env):
    root, _, user = env
    svc, uid = root.services["skills"], user["id"]
    md = build_skill_md("x", "d", "b")
    with pytest.raises(ValueError, match="SKILL.md"):
        await svc.import_zip(uid, zip_b64({"readme.md": "z"}))
    with pytest.raises(ValueError, match="SKILL.md"):
        await svc.import_zip(uid, zip_b64({"a/SKILL.md": md, "b/SKILL.md": md}))
    with pytest.raises(ValueError, match="sembolik"):
        await svc.import_zip(uid, zip_b64({"SKILL.md": md}, symlink="link.md"))
    with pytest.raises(ValueError, match="zip"):
        await svc.import_zip(uid, base64.b64encode(b"zip degil").decode())
    with pytest.raises(ValueError, match="geçersiz dosya verisi"):
        await svc.import_zip(uid, "###")
    # yol kaçışı: ../ dosyalar atlanır, dışarıya hiçbir şey yazılmaz
    res = await svc.import_zip(uid, zip_b64({"SKILL.md": build_skill_md("tr", "d", "b"), "../evil.md": "z"}))
    assert res["skipped"] == ["../evil.md"]
    assert not (svc.store.root / "evil.md").exists() and not (svc.store.root.parent / "evil.md").exists()


async def test_import_zip_without_frontmatter_needs_description(env):
    root, _, user = env
    with pytest.raises(ValueError, match="açıklama"):
        await root.services["skills"].import_zip(user["id"], zip_b64({"SKILL.md": "sadece metin"}, ), "elle-ad")


# ---------------------------------------------------------------- RPC
async def test_rpc_endpoints_are_user_scoped(env):
    root, _, ayse = env
    await new_user(root, "mehmet")
    transport = httpx.ASGITransport(app=root.services["http"].app)
    H = {"X-Harness": "1"}

    async def rpc(c, ns, method, **args):
        return (await c.post(f"/api/rpc/{ns}/{method}", headers=H, json={"args": args})).json()

    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c, \
            httpx.AsyncClient(transport=transport, base_url="http://test") as d:
        assert (await c.post("/auth/login", json={"username": "ayse", "password": "parola1234"})).status_code == 200
        assert (await d.post("/auth/login", json={"username": "mehmet", "password": "parola1234"})).status_code == 200
        assert (await rpc(c, "me", "get"))["result"]["features"]["skills"] is True
        saved = await rpc(c, "skills", "save", skill=skill())
        assert saved["ok"] and saved["result"]["enabled"] is True
        bad = await rpc(c, "skills", "save", skill={**skill(), "id": "Kötü"})
        assert not bad["ok"] and "skill adı" in bad["error"]["message"]
        assert [s["id"] for s in (await rpc(c, "skills", "list"))["result"]["skills"]] == ["kod"]
        assert (await rpc(d, "skills", "list"))["result"]["skills"] == []                 # başkasınınki görünmez
        assert not (await rpc(d, "skills", "get", id="kod"))["ok"]
        assert not (await rpc(d, "skills", "remove", id="kod"))["ok"]
        assert (await rpc(c, "skills", "put_file", id="kod", path="a.md", content="x"))["ok"]
        assert (await rpc(c, "skills", "get", id="kod"))["result"]["contents"] == {"a.md": "x"}
        assert (await rpc(c, "skills", "delete_file", id="kod", path="a.md"))["ok"]
        imp = await rpc(c, "skills", "import_zip", data=zip_b64({"SKILL.md": build_skill_md("z", "d", "b")}))
        assert imp["ok"] and imp["result"]["id"] == "z"
        s = (await rpc(c, "sessions", "create", mode="auto"))["result"]
        assert (await rpc(c, "skills", "session_set", session_id=s["id"], id="kod", active=False))["ok"]
        view = {v["id"]: v for v in (await rpc(c, "skills", "session", session_id=s["id"]))["result"]}
        assert view["kod"]["active"] is False and view["kod"]["overridden"] and view["z"]["active"]
        assert not (await rpc(d, "skills", "session", session_id=s["id"]))["ok"]          # başkasının oturumu
        assert not (await rpc(d, "skills", "session_set", session_id=s["id"], id="kod", active=True))["ok"]
        assert (await rpc(c, "skills", "remove", id="kod"))["ok"]


# ---------------------------------------------------------------- birim
def test_frontmatter_roundtrip_and_slug():
    md = build_skill_md("a", "Açıklama: iki nokta, \"tırnak\" ve # işareti", "Gövde\n\n---\nnot")
    meta, body = parse_skill_md(md)
    assert meta["description"] == "Açıklama: iki nokta, \"tırnak\" ve # işareti" and body.strip() == "Gövde\n\n---\nnot"
    assert parse_skill_md("frontmatter yok") == ({}, "frontmatter yok")
    assert slugify("  Kod Inceleme!! ") == "kod-inceleme" and slugify("!!!") == ""
    assert Config().max_skills_per_user == 100 and Config().max_listed == 50


# ------------------------------------------------------- update_skill (onaylı düzenleme)
async def run_tool(root, user, fake_llm, decision, *steps):
    """Etkileşimli oturumda adımları çalıştırır; onay kartını `decision` ile yanıtlar."""
    agent = await root.services["agents"].create(user["id"], origin="web", mode="ask")
    fake_llm.script = [*steps, text("tamam")]
    box: list = []
    task = asyncio.create_task(answer_next(root, user, decision, box)) if decision else None
    agent.followup("düzenle")
    await agent.wait_idle(10)
    if task:
        await task
    results = [e["data"] for e in agent.session.events if e["type"] == "tool/result"]
    return agent, box, results


async def test_update_skill_requires_approval_shows_diff_and_keeps_state(env, fake_llm):
    root, _, user = env
    svc, uid = root.services["skills"], user["id"]
    await svc.save(uid, skill(files={"a.md": "eski dosya"}))
    await svc.set_enabled(uid, "kod", False)
    agent, box, res = await run_tool(root, user, fake_llm, "allow", call(
        "update_skill", skill="kod", description="Yeni açıklama", body="# Adımlar\n1. Oku\n2. DEĞİŞTİ",
        file="a.md", file_content="yeni dosya", reason="güncel"))
    d = box[0]["detail"]
    assert box[0]["kind"] == "skill" and "güncelle" in box[0]["title"].lower() and d["gerekçe"] == "güncel"
    assert "Kod incelerken kullan" in d["açıklama"] and "Yeni açıklama" in d["açıklama"]      # önce → sonra
    assert "-2. Yorumla" in d["SKILL.md (fark)"] and "+2. DEĞİŞTİ" in d["SKILL.md (fark)"]
    assert "yeni dosya" in d["a.md"] and not res[0]["is_error"]
    got = svc.get(uid, "kod")
    assert got["description"] == "Yeni açıklama" and got["body"].endswith("2. DEĞİŞTİ")
    assert got["contents"] == {"a.md": "yeni dosya"}
    assert got["enabled"] is False                                  # açık/kapalı durumu değişmez


async def test_update_skill_partial_keeps_other_fields(env, fake_llm):
    root, _, user = env
    svc, uid = root.services["skills"], user["id"]
    await svc.save(uid, skill(files={"a.md": "x"}))
    await run_tool(root, user, fake_llm, "allow", call("update_skill", skill="kod", description="sadece açıklama"))
    got = svc.get(uid, "kod")
    assert got["description"] == "sadece açıklama" and got["body"].endswith("2. Yorumla") and got["contents"] == {"a.md": "x"}


async def test_update_skill_denied_changes_nothing(env, fake_llm):
    root, _, user = env
    svc, uid = root.services["skills"], user["id"]
    await svc.save(uid, skill())
    _, _, res = await run_tool(root, user, fake_llm, "deny", call("update_skill", skill="kod", body="KÖTÜ"))
    assert "kabul etmedi" in res[0]["content"] and svc.get(uid, "kod")["body"].endswith("2. Yorumla")


async def test_update_skill_errors_without_asking(env, fake_llm):
    root, _, ayse = env
    mehmet = await new_user(root, "mehmet")
    await root.services["skills"].save(mehmet["id"], skill("mehmetin"))
    await root.services["skills"].save(ayse["id"], skill())
    _, _, res = await run_tool(
        root, ayse, fake_llm, None,
        call("update_skill", skill="mehmetin", body="ele geçir"),            # başkasının skill'i
        call("update_skill", skill="yok", body="x"),
        call("update_skill", skill="kod", file="a.md"),                      # file_content eksik
        call("update_skill", skill="kod", file="run.exe", file_content="x"),
        call("update_skill", skill="kod", body="# Adımlar\n1. Oku\n2. Yorumla"))   # değişiklik yok
    assert [r["is_error"] for r in res] == [True, True, True, True, False]
    assert "tanımlı değil" in res[0]["content"] and "birlikte" in res[2]["content"]
    assert "değişiklik yok" in res[4]["content"]
    assert root.services["skills"].get(mehmet["id"], "mehmetin")["body"].endswith("2. Yorumla")


async def test_update_skill_refused_for_non_interactive(env, fake_llm):
    root, _, user = env
    await root.services["skills"].save(user["id"], skill())
    agent = await root.services["agents"].create(user["id"], origin="api", mode="auto")
    fake_llm.script = [call("update_skill", skill="kod", body="x"), text("x")]
    await agent.run("dene", timeout=10)
    r = next(e["data"] for e in agent.session.events if e["type"] == "tool/result")
    assert r["is_error"] and "düzenleyemez" in r["content"]
    assert root.services["skills"].get(user["id"], "kod")["body"].endswith("2. Yorumla")


# ------------------------------------------------- alt ajan izni ebeveynden bağımsız (zamanlanmış görev senaryosu)
async def test_scheduled_root_without_skills_still_gives_profile_subagent_its_skill(env, fake_llm):
    root, _, user = env
    svc, uid = root.services["skills"], user["id"]
    await svc.save(uid, skill(), enabled=True)
    await root.services["subagents"].save(uid, name="uzman", description="d", instructions="Rolün: uzman. Skill kullan.", tools=["read_file"])
    svc.set_profile(uid, "uzman", ["kod"])
    await svc.set_session(await root.services["agents"].create(uid, mode="auto"), "kod", False, by="kullanıcı")
    sched = await root.services["agents"].create(uid, origin="schedule", mode="auto")      # zamanlanmış ana oturum
    await svc.set_session(sched, "kod", False, by="test")                                   # ana oturumda skill kapalı
    assert ids(root, sched) == set()
    seen = {}

    def respond(body):
        sysmsg = body["messages"][0]["content"]
        if "Rolün: uzman" in sysmsg:
            seen["tools"] = {t["function"]["name"] for t in body["tools"]}
            seen["system"] = sysmsg
            last = body["messages"][-1]
            return text("okudum: " + last["content"][:12]) if last["role"] == "tool" else {
                "tool_calls": [{"name": "skill_read", "arguments": {"skill": "kod"}}]}
        return text("bitti")

    fake_llm.script = [respond] * 6
    res = await root.services["subagents"].spawn(sched, "skill'i oku", profile="uzman", timeout=10)
    assert res["status"] == "stop" and "okudum: # Adımlar" in res["output"]
    assert seen["tools"] == {"read_file", "skill_read", "skill_list"}       # izin listesi skill araçlarını gizlemedi
    assert "- kod: Kod incelerken kullan" in seen["system"]


async def test_tool_allowlist_hides_skill_tools_without_grant(env):
    root, _, user = env
    svc, uid = root.services["skills"], user["id"]
    await svc.save(uid, skill())
    await root.services["subagents"].save(uid, name="dar", description="d", instructions="i", tools=["read_file"])
    parent = await root.services["agents"].create(uid, mode="auto")
    child = await root.services["agents"].create(uid, origin="parent", parent=parent, profile="dar")
    assert {t.name for t in root.services["tools"].list(child)} == {"read_file"}          # yetki yok → skill araçları da yok
    svc.set_profile(uid, "dar", ["kod"])
    assert {t.name for t in root.services["tools"].list(child)} == {"read_file", "skill_read", "skill_list"}


async def test_profile_root_session_gets_profile_skills(env):
    root, _, user = env
    svc, uid = root.services["skills"], user["id"]
    await svc.save(uid, skill())
    await root.services["subagents"].save(uid, name="uzman", description="d", instructions="i", tools=None)
    svc.set_profile(uid, "uzman", ["kod"])
    a = await root.services["agents"].create(uid, origin="schedule", mode="auto", profile="uzman")   # profille açılmış ana oturum
    await svc.set_session(a, "kod", False, by="test")
    assert a.parent is None and ids(root, a) == {"kod"}
