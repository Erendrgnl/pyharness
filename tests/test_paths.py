"""Yol sınırı: bir ajan yalnızca kendisine tanımlı köklere (ve altlarına) erişir; dosya araçları ve bash bunu uygular."""
from __future__ import annotations

import asyncio
import os
import shutil
import socket
import sys

import pytest
import yaml
from fake_llm import call, text
from harness.app import build
from harness.plugins import shell as shell_mod
from harness.plugins.shell import Sandbox, bwrap_args, seatbelt_profile

from conftest import CONFIG, make_link

HAS_SEATBELT = sys.platform == "darwin" and shutil.which("sandbox-exec") is not None
needs_seatbelt = pytest.mark.skipif(not HAS_SEATBELT, reason="sandbox-exec (macOS) gerekli")


async def make_app(tmp_path, fake_llm, sandbox=None, grantable=None, name="data"):
    data = tmp_path / name
    data.mkdir(parents=True, exist_ok=True)
    cfg = yaml.safe_load(CONFIG)
    cfg["agent"]["max_steps"] = 40
    if sandbox is not None:
        cfg["sandbox"] = sandbox
    if grantable is not None:
        cfg["workspace"] = {"per_user": True, "grantable_roots": grantable}
    (data / "config.yaml").write_text(yaml.safe_dump(cfg), encoding="utf-8")
    root, _ = await build(data, extra_services={"llm_transport": fake_llm.transport})
    user = await root.services["auth"].create_user("ayse", "parola1234", "user")
    return root, user, data


@pytest.fixture
def tree(tmp_path):
    """izinli/ (alt klasörlü), baska/ (gizli), izinli-kotu/ (ada benzeyen kardeş)."""
    (tmp_path / "izinli" / "alt" / "derin").mkdir(parents=True)
    (tmp_path / "izinli" / "alt" / "derin" / "ok.txt").write_text("izinli-icerik", encoding="utf-8")
    (tmp_path / "izinli" / "kok.txt").write_text("kok-icerik", encoding="utf-8")
    (tmp_path / "baska").mkdir()
    (tmp_path / "baska" / "gizli.txt").write_text("GIZLI-ICERIK", encoding="utf-8")
    (tmp_path / "izinli-kotu").mkdir()
    (tmp_path / "izinli-kotu" / "x.txt").write_text("KARDES-ICERIK", encoding="utf-8")
    return tmp_path


def results(agent):
    return [e["data"] for e in agent.session.events if e["type"] == "tool/result"]


async def run_calls(agent, fake_llm, *calls):
    fake_llm.script = [*calls, text("bitti")]
    await agent.run("dene", timeout=20)
    return results(agent)


# ---------------------------------------------------------------- zamanlanmış görev yolları
async def test_scheduled_task_only_reaches_defined_paths_and_their_subfolders(tmp_path, fake_llm, tree):
    root, user, _ = await make_app(tmp_path / "app", fake_llm)
    try:
        sched = root.services["scheduler"]
        row = await sched.create(user["id"], name="g", prompt="oku", cron="0 9 * * *", mode="auto",
                                 paths=[{"path": str(tree / "izinli"), "write": False}])
        assert row["paths"] == [{"path": str((tree / "izinli").resolve()), "write": False}]
        fake_llm.script = [
            call("read_file", path=str(tree / "izinli" / "kok.txt")),
            call("read_file", path=str(tree / "izinli" / "alt" / "derin" / "ok.txt")),     # alt klasörler serbest
            call("read_file", path=str(tree / "baska" / "gizli.txt")),                       # tanımsız yol
            call("read_file", path=str(tree / "izinli-kotu" / "x.txt")),                     # ada benzeyen kardeş
            call("read_file", path=str(tree / "izinli" / ".." / "baska" / "gizli.txt")),     # .. ile kaçış
            call("write_file", path=str(tree / "izinli" / "yeni.txt"), content="x"),         # okuma yolu, yazma yok
            call("list_dir", path=str(tree)),                                                # üst klasör
            text("bitti")]
        sid = await sched.run_now(row["id"], user["id"])
        agent = root.services["agents"].get(sid)
        await asyncio.sleep(0.1)                                                       # görev arka planda başlıyor
        await agent.wait_idle(20)
        r = results(agent)
        assert "izinli-icerik" in r[1]["content"] and "kok-icerik" in r[0]["content"]
        assert all(x["is_error"] for x in r[2:]) and len(r) == 7
        assert "GIZLI-ICERIK" not in "".join(x["content"] for x in r) and "KARDES-ICERIK" not in "".join(x["content"] for x in r)
        assert not (tree / "izinli" / "yeni.txt").exists()
        assert "izinli" in fake_llm.requests[0]["messages"][0]["content"] and "erişemezsin" in fake_llm.requests[0]["messages"][0]["content"]
    finally:
        await root.dispose()


async def test_scheduled_task_without_paths_sees_only_its_workspace(tmp_path, fake_llm, tree):
    root, user, _ = await make_app(tmp_path / "app", fake_llm)
    try:
        sched = root.services["scheduler"]
        row = await sched.create(user["id"], name="g", prompt="oku", cron="0 9 * * *", mode="auto")
        ws = root.services["workspace"].for_user(user["id"])
        (ws / "benim.txt").write_text("ws-icerik", encoding="utf-8")
        fake_llm.script = [call("read_file", path="benim.txt"), call("read_file", path=str(tree / "izinli" / "kok.txt")),
                           call("request_access", path=str(tree / "izinli"), reason="deneme"), text("bitti")]
        sid = await sched.run_now(row["id"], user["id"])
        agent = root.services["agents"].get(sid)
        await asyncio.sleep(0.1)                                                       # görev arka planda başlıyor
        await agent.wait_idle(20)
        r = results(agent)
        assert "ws-icerik" in r[0]["content"] and r[1]["is_error"] and r[2]["is_error"]      # kendi kendine izin de isteyemez
        assert agent.grants == []
    finally:
        await root.dispose()


async def test_subagents_of_scheduled_task_are_bound_by_the_same_paths(tmp_path, fake_llm, tree):
    root, user, _ = await make_app(tmp_path / "app", fake_llm)
    try:
        subs = root.services["subagents"]
        await subs.save(user["id"], name="gezgin", description="d", instructions="Rolün: gezgin", tools=None)
        await subs.save(user["id"], name="ozel", description="d", instructions="Rolün: ozel", tools=None,
                        paths=[{"path": str(tree / "baska"), "write": False}])
        sched = root.services["scheduler"]
        row = await sched.create(user["id"], name="g", prompt="x", cron="0 9 * * *", mode="auto",
                                 paths=[{"path": str(tree / "izinli"), "write": False}])
        parent = await root.services["agents"].create(user["id"], origin="schedule", mode="auto")
        parent.extra_roots = row["paths"]
        seen = []

        def respond(body):
            sysmsg = body["messages"][0]["content"]
            if "Rolün:" not in sysmsg:
                return text("bitti")
            last = body["messages"][-1]
            if last["role"] == "tool":
                seen.append(last["content"])
                targets = [tree / "baska" / "gizli.txt", tree / "izinli-kotu" / "x.txt"]
                if len(seen) < 3:
                    return call("read_file", path=str(targets[len(seen) - 1]))
                return text("tamam")
            return call("read_file", path=str(tree / "izinli" / "kok.txt"))

        fake_llm.script = [respond] * 30
        await subs.spawn(parent, "genel", profile="gezgin", timeout=20)
        assert "kok-icerik" in seen[0] and "GIZLI" not in seen[1] and "KARDES" not in seen[2]      # ebeveynin yolu geçerli, dışarısı kapalı
        seen.clear()
        await subs.spawn(parent, "özel", profile="ozel", timeout=20)
        assert "kok-icerik" in seen[0] and "GIZLI-ICERIK" in seen[1] and "KARDES" not in seen[2]   # profil yolu ayrıca verilmiş
    finally:
        await root.dispose()


async def test_path_definitions_are_validated(tmp_path, fake_llm, tree):
    root, user, data = await make_app(tmp_path / "app", fake_llm)
    try:
        sched = root.services["scheduler"]
        for bad, msg in [([{"path": str(tree / "yok")}], "bulunamadı"), ([{"path": "/"}], "kök dizin"),
                         ([{"path": str(data)}], "veri dizin"), ([{"path": str(data / "config.yaml")}], "veri dizin")]:
            with pytest.raises(ValueError, match=msg):
                await sched.create(user["id"], name="g", prompt="x", cron="0 9 * * *", paths=bad)
            with pytest.raises(ValueError, match=msg):
                await root.services["subagents"].save(user["id"], name="ajan", description="d", instructions="i", paths=bad)
        ws = root.services["workspace"].for_user(user["id"])
        (ws / "raporlar").mkdir()
        row = await sched.create(user["id"], name="g", prompt="x", cron="0 9 * * *",
                                 paths=[{"path": "raporlar", "write": True}, "raporlar", {"path": str(ws / "raporlar")}])
        assert row["paths"] == [{"path": str((ws / "raporlar").resolve()), "write": True}]       # göreli yol, tekilleştirme, yazma kazanır
        upd = await sched.update(row["id"], user["id"], paths=[])
        assert upd["paths"] == []
    finally:
        await root.dispose()


async def test_grantable_roots_limit_standing_paths_too(tmp_path, fake_llm, tree):
    root, user, _ = await make_app(tmp_path / "app", fake_llm, grantable=[str(tree / "izinli")])
    try:
        sched = root.services["scheduler"]
        await sched.create(user["id"], name="g", prompt="x", cron="0 9 * * *", paths=[{"path": str(tree / "izinli" / "alt")}])
        with pytest.raises(ValueError, match="izin verilebilir köklerin dışında"):
            await sched.create(user["id"], name="g2", prompt="x", cron="0 9 * * *", paths=[{"path": str(tree / "baska")}])
    finally:
        await root.dispose()


async def test_deleted_path_silently_drops_out_of_roots(tmp_path, fake_llm, tree):
    root, user, _ = await make_app(tmp_path / "app", fake_llm)
    try:
        agent = await root.services["agents"].create(user["id"], origin="schedule", mode="auto")
        agent.extra_roots = [{"path": str(tree / "izinli"), "write": False}, {"path": str(tree / "silinmis"), "write": True}]
        roots = [str(p) for p, _ in root.services["access"].roots(agent)]
        assert str((tree / "izinli").resolve()) in roots and not any("silinmis" in r for r in roots)
    finally:
        await root.dispose()


async def test_profile_paths_are_standing_for_profile_sessions(tmp_path, fake_llm, tree):
    root, user, _ = await make_app(tmp_path / "app", fake_llm)
    try:
        await root.services["subagents"].save(user["id"], name="ozel", description="d", instructions="i", tools=None,
                                              paths=[{"path": str(tree / "izinli"), "write": True}])
        a = await root.services["agents"].create(user["id"], origin="schedule", mode="auto", profile="ozel")
        r = await run_calls(a, fake_llm, call("write_file", path=str(tree / "izinli" / "alt" / "yeni.txt"), content="y"),
                            call("write_file", path=str(tree / "baska" / "yeni.txt"), content="y"))
        assert not r[0]["is_error"] and r[1]["is_error"]
        assert (tree / "izinli" / "alt" / "yeni.txt").read_text(encoding="utf-8") == "y" and not (tree / "baska" / "yeni.txt").exists()
    finally:
        await root.dispose()


async def test_saving_profile_keeps_paths_unless_given_and_agent_cannot_change_them(tmp_path, fake_llm, tree):
    root, user, _ = await make_app(tmp_path / "app", fake_llm)
    try:
        subs = root.services["subagents"]
        await subs.save(user["id"], name="ozel", description="d", instructions="i", paths=[{"path": str(tree / "izinli")}])
        await subs.save(user["id"], name="ozel", description="yeni", instructions="i")                   # paths verilmedi → korunur
        assert subs.get(user["id"], "ozel")["paths"] == [{"path": str((tree / "izinli").resolve()), "write": False}]
        agent = await root.services["agents"].create(user["id"], origin="web", mode="auto")
        assert "paths" not in root.services["tools"].get("save_subagent").parameters.model_fields      # ajan yol tanımlayamaz
        await subs.save(user["id"], name="ozel", description="yeni", instructions="i", paths=[])
        assert subs.get(user["id"], "ozel")["paths"] == []
    finally:
        await root.dispose()


async def test_old_databases_get_paths_columns(tmp_path, fake_llm, tree):
    root, user, data = await make_app(tmp_path / "app", fake_llm, name="d")
    await root.services["subagents"].save(user["id"], name="ozel", description="d", instructions="i")
    await root.services["db"].execute("ALTER TABLE schedules DROP COLUMN paths")
    await root.services["db"].execute("ALTER TABLE subagent_defs DROP COLUMN paths")
    await root.dispose()
    root2, _ = await build(data, extra_services={"llm_transport": fake_llm.transport})        # eski şemayla yeniden aç
    try:
        db = root2.services["db"]
        assert "paths" in {r["name"] for r in await db.fetchall("PRAGMA table_info(schedules)")}
        assert "paths" in {r["name"] for r in await db.fetchall("PRAGMA table_info(subagent_defs)")}
        assert root2.services["subagents"].get(user["id"], "ozel")["paths"] == []
        row = await root2.services["scheduler"].create(user["id"], name="g", prompt="x", cron="0 9 * * *",
                                                       paths=[{"path": str(tree / "izinli")}])
        assert row["paths"][0]["path"].endswith("izinli")
    finally:
        await root2.dispose()


# ------------------------------------------------- dosya araçlarında sembolik bağlantı kaçağı
async def test_symlinks_pointing_outside_are_invisible_to_search_tools(tmp_path, fake_llm, tree):
    root, user, _ = await make_app(tmp_path / "app", fake_llm)
    try:
        agent = await root.services["agents"].create(user["id"], mode="auto")
        ws = agent.workspace
        make_link(ws / "dosya-baglantisi.txt", tree / "baska" / "gizli.txt")
        make_link(ws / "klasor-baglantisi", tree / "baska")
        (ws / "normal.txt").write_text("GIZLI-ICERIK benzeri ama normal dosya", encoding="utf-8")
        r = await run_calls(agent, fake_llm, call("grep", pattern="GIZLI"), call("list_dir", path="."),
                            call("find_files", pattern="**/*"), call("read_file", path="dosya-baglantisi.txt"),
                            call("read_file", path="klasor-baglantisi/gizli.txt"))
        assert "normal.txt" in r[0]["content"] and "dosya-baglantisi" not in r[0]["content"] and "klasor-baglantisi" not in r[0]["content"]
        assert "GIZLI-ICERIK" not in r[0]["content"].replace("GIZLI-ICERIK benzeri", "")            # dış dosyanın içeriği sızmadı
        assert "baglantisi" not in r[1]["content"] and "baglantisi" not in r[2]["content"] and "normal.txt" in r[1]["content"]
        assert r[3]["is_error"] and r[4]["is_error"]
    finally:
        await root.dispose()


# ---------------------------------------------------------------- sandbox birimleri
def test_bwrap_args_expose_only_system_dirs_and_roots():
    present = {"/usr", "/etc", "/lib", "/opt/extra"}
    args = bwrap_args([("/w", True), ("/r", False)], ["/opt/extra"], "/w", False,
                      exists=lambda p: p in present, islink=lambda p: p in ("/bin", "/lib"), readlink=lambda p: "usr" + p)
    joined = " ".join(args)
    assert "--ro-bind / /" not in joined and "--ro-bind /usr /usr" in joined and "--ro-bind /etc /etc" in joined
    assert "--symlink usr/bin /bin" in joined and "--symlink usr/lib /lib" in joined and "--ro-bind /opt/extra /opt/extra" in joined
    assert "--bind /w /w" in joined and "--ro-bind /r /r" in joined and "--chdir /w" in joined and "--unshare-net" in joined
    assert "/home" not in joined and "/var" not in joined and args[-1] == "--"
    assert "--unshare-net" not in bwrap_args([("/w", True)], [], "/w", True, exists=lambda p: False, islink=lambda p: False)


@pytest.mark.skipif(sys.platform == "win32", reason="Seatbelt profili POSIX yolları içerir (macOS)")
def test_seatbelt_profile_limits_reads_and_writes_to_roots(tmp_path):
    w, r = tmp_path / "w", tmp_path / "r"
    w.mkdir(), r.mkdir()
    prof = seatbelt_profile([(str(w), True), (str(r), False)], [], False)
    real_w, real_r = os.path.realpath(w), os.path.realpath(r)
    assert "(deny file-read-data)" in prof and "(deny file-write*)" in prof and "(deny network*)" in prof
    write_line = next(ln for ln in prof.splitlines() if ln.startswith("(allow file-write*"))
    assert real_w in write_line and real_r not in write_line                       # salt okunur kök yazılamaz
    assert real_r in next(ln for ln in prof.splitlines() if ln.startswith("(allow file-read-data"))
    assert "(deny network*)" not in seatbelt_profile([(str(w), True)], [], True)
    with pytest.raises(ValueError):
        seatbelt_profile([('/tmp/kotu"yol', True)], [], False)


def test_sandbox_mode_resolution(monkeypatch):
    class Ctx:
        def __init__(self, mode):
            self.settings = type("S", (), {"sandbox": type("C", (), {"mode": mode, "allow_network": False, "extra_read_paths": []})()})()

    monkeypatch.setattr(shell_mod.shutil, "which", lambda n: None)
    assert Sandbox(Ctx("auto")).mode == "none" and not Sandbox(Ctx("auto")).confined
    with pytest.raises(RuntimeError, match="bwrap"):
        Sandbox(Ctx("bwrap"))
    with pytest.raises(RuntimeError, match="sandbox-exec"):
        Sandbox(Ctx("seatbelt"))
    monkeypatch.setattr(shell_mod.shutil, "which", lambda n: "/usr/bin/bwrap" if n == "bwrap" else None)
    assert Sandbox(Ctx("auto")).mode == "bwrap"
    monkeypatch.setattr(shell_mod.shutil, "which", lambda n: "/usr/bin/sandbox-exec" if n == "sandbox-exec" else None)
    monkeypatch.setattr(shell_mod.sys, "platform", "darwin")
    assert Sandbox(Ctx("auto")).mode == "seatbelt"
    assert Sandbox(Ctx("none")).mode == "none"


def test_sandbox_settings_defaults():
    from harness.settings import SandboxSettings
    s = SandboxSettings()
    assert s.mode == "none" and s.allow_network is False and s.extra_read_paths == [] and s.allow_unconfined_unattended is False
    assert s.path_guard is True
    with pytest.raises(ValueError):
        SandboxSettings(mode="docker")


# ------------------------------------------------- bash: sandbox yoksa gözetimsiz ajan kullanamaz
async def test_unattended_agents_cannot_use_unconfined_bash_when_path_guard_is_off(tmp_path, fake_llm):
    root, user, _ = await make_app(tmp_path / "a", fake_llm, sandbox={"mode": "none", "path_guard": False})
    try:
        for origin in ("schedule", "api"):
            a = await root.services["agents"].create(user["id"], origin=origin, mode="auto")
            r = await run_calls(a, fake_llm, call("bash", command="echo calisti"))
            assert r[0]["is_error"] and "kullanılamaz" in r[0]["content"] and "calisti" not in r[0]["content"]
        parent = await root.services["agents"].create(user["id"], origin="schedule", mode="auto")
        child = await root.services["agents"].create(user["id"], origin="parent", parent=parent, mode="auto")
        child.interactive = parent.interactive
        r = await run_calls(child, fake_llm, call("bash", command="echo calisti"))
        assert r[0]["is_error"]                                                        # alt ajan da gözetimsiz
        web = await root.services["agents"].create(user["id"], origin="web", mode="auto")
        r = await run_calls(web, fake_llm, call("bash", command="echo calisti"))
        assert not r[0]["is_error"] and "calisti" in r[0]["content"]                  # kullanıcı başında: serbest (kısıtsız mod)
    finally:
        await root.dispose()
    root, user, _ = await make_app(tmp_path / "b", fake_llm, sandbox={"mode": "none", "path_guard": False,
                                                                       "allow_unconfined_unattended": True})
    try:
        a = await root.services["agents"].create(user["id"], origin="schedule", mode="auto")
        r = await run_calls(a, fake_llm, call("bash", command="echo calisti"))
        assert not r[0]["is_error"] and "calisti" in r[0]["content"]                  # yönetici bilerek açtıysa
    finally:
        await root.dispose()


# ------------------------------------------------- bash: gerçek sınırlama (macOS Seatbelt)
@needs_seatbelt
async def test_bash_is_confined_to_roots_with_seatbelt(tmp_path, fake_llm, tree):
    root, user, data = await make_app(tmp_path / "app", fake_llm, sandbox={"mode": "seatbelt", "allow_network": False})
    try:
        assert root.services["shell"].sandbox.mode == "seatbelt"
        agent = await root.services["agents"].create(user["id"], origin="schedule", mode="auto")
        agent.extra_roots = [{"path": str(tree / "izinli"), "write": False}]
        ws = agent.workspace
        r = await run_calls(
            agent, fake_llm,
            call("bash", command=f"cat '{tree}/izinli/alt/derin/ok.txt'"),               # tanımlı yolun alt klasörü
            call("bash", command=f"cat '{tree}/baska/gizli.txt'"),                        # tanımsız yol
            call("bash", command=f"cat '{tree}/izinli-kotu/x.txt'"),                      # ada benzeyen kardeş
            call("bash", command=f"cat '{tree}/izinli/../baska/gizli.txt'"),              # .. ile kaçış
            call("bash", command=f"ls '{tree}'"),                                         # üst klasör listesi
            call("bash", command=f"cat '{data}/config.yaml'"),                            # harness veri dizini
            call("bash", command=f"echo x > '{tree}/izinli/yazildi.txt'"),                # okuma kökünde yazma
            call("bash", command=f"echo x > '{tree}/baska/yazildi.txt'"),                 # tanımsız yolda yazma
            call("bash", command="echo ws > ws-dosya.txt && cat ws-dosya.txt && echo $HOME && ls -a $TMPDIR >/dev/null && echo tmp-ok"),
            call("bash", command="cat /etc/hosts | head -1; ls /usr/bin | head -1"),     # sistem komutları/dosyaları çalışır
            call("bash", command=f"ln -s '{tree}/baska/gizli.txt' ws-baglanti.txt; cat ws-baglanti.txt"),   # bağlantı kurup okuma
        )
        assert "izinli-icerik" in r[0]["content"]
        for i in (1, 2, 3, 5):
            assert "Operation not permitted" in r[i]["content"] or "No such file" in r[i]["content"], r[i]["content"]
        assert "GIZLI-ICERIK" not in "".join(x["content"] for x in r) and "KARDES-ICERIK" not in "".join(x["content"] for x in r)
        listing = r[4]["content"].split("[sandbox]")[0]                                  # ls çıktısı (yönlendirme notu hariç)
        assert "baska" not in listing and "izinli" not in listing
        assert "api_key" not in r[5]["content"] and "secret" not in r[5]["content"].lower().replace("operation not permitted", "")
        assert not (tree / "izinli" / "yazildi.txt").exists() and not (tree / "baska" / "yazildi.txt").exists()
        assert "ws" in r[8]["content"] and str(ws) in r[8]["content"] and "tmp-ok" in r[8]["content"]
        assert (ws / "ws-dosya.txt").read_text(encoding="utf-8").strip() == "ws"
        assert "127.0.0.1" in r[9]["content"] or "##" in r[9]["content"]
        assert "Operation not permitted" in r[10]["content"]                              # bağlantı kurulabilir ama içi okunamaz
        # sandbox'ın ağ engeli: yerel bir sunucuya bile bağlanamaz
        srv = await asyncio.start_server(lambda r, w: w.close(), "127.0.0.1", 0)
        port = srv.sockets[0].getsockname()[1]
        r = await run_calls(agent, fake_llm, call("bash", command=f"(exec 3<>/dev/tcp/127.0.0.1/{port}) 2>&1 && echo BAGLANDI || echo reddedildi"))
        srv.close()
        assert "reddedildi" in r[-1]["content"] and "BAGLANDI" not in r[-1]["content"]
    finally:
        await root.dispose()


@needs_seatbelt
async def test_bash_write_root_and_session_grants_apply_to_sandbox(tmp_path, fake_llm, tree):
    root, user, _ = await make_app(tmp_path / "app", fake_llm, sandbox={"mode": "seatbelt"})
    try:
        agent = await root.services["agents"].create(user["id"], origin="web", mode="auto")
        await root.services["access"].grant(agent, str(tree / "izinli"), True, by="test")           # oturum izni (yazılabilir)
        r = await run_calls(agent, fake_llm,
                            call("bash", command=f"echo y > '{tree}/izinli/alt/yeni.txt' && cat '{tree}/izinli/alt/yeni.txt'"),
                            call("bash", command=f"cat '{tree}/baska/gizli.txt'"))
        assert "y" in r[0]["content"] and "Operation not permitted" in r[1]["content"]
        await root.services["access"].revoke(agent, str((tree / "izinli").resolve()))              # geri alınınca bash de kapanır
        r = await run_calls(agent, fake_llm, call("bash", command=f"cat '{tree}/izinli/kok.txt'"))
        assert "Operation not permitted" in r[-1]["content"]
    finally:
        await root.dispose()


@needs_seatbelt
async def test_extra_read_paths_and_network_toggle(tmp_path, fake_llm, tree):
    root, user, _ = await make_app(tmp_path / "app", fake_llm,
                                   sandbox={"mode": "seatbelt", "extra_read_paths": [str(tree / "baska")], "allow_network": True})
    try:
        agent = await root.services["agents"].create(user["id"], origin="schedule", mode="auto")
        r = await run_calls(agent, fake_llm, call("bash", command=f"cat '{tree}/baska/gizli.txt'"),
                            call("bash", command=f"echo z > '{tree}/baska/yaz.txt'"))
        assert "GIZLI-ICERIK" in r[0]["content"] and "Operation not permitted" in r[1]["content"]   # ek okuma yolu yazma vermez
        srv = await asyncio.start_server(lambda r, w: w.close(), "127.0.0.1", 0)
        port = srv.sockets[0].getsockname()[1]
        r = await run_calls(agent, fake_llm, call("bash", command=f"(exec 3<>/dev/tcp/127.0.0.1/{port}) 2>&1 && echo BAGLANDI || echo reddedildi"))
        srv.close()
        assert "BAGLANDI" in r[-1]["content"]
    finally:
        await root.dispose()


# ------------------------------------------------- reddin sebebi anlaşılır olmalı; cwd için okuma izni yeter (sandbox açıkken)
@needs_seatbelt
async def test_cwd_needs_only_read_permission_when_sandboxed_and_errors_explain_why(tmp_path, fake_llm, tree):
    root, user, _ = await make_app(tmp_path / "app", fake_llm, sandbox={"mode": "seatbelt", "allow_network": False})
    try:
        agent = await root.services["agents"].create(user["id"], origin="schedule", mode="auto")
        agent.extra_roots = [{"path": str(tree / "izinli"), "write": False}, {"path": str(tree / "yazilabilir"), "write": True}]
        (tree / "yazilabilir").mkdir()
        r = await run_calls(
            agent, fake_llm,
            call("bash", command="cat kok.txt", cwd=str(tree / "izinli")),                 # okuma kökünde okumak: serbest
            call("bash", command="touch yeni.txt", cwd=str(tree / "izinli")),              # okuma kökünde yazmak: OS reddeder + açıklama
            call("bash", command="touch yeni.txt", cwd=str(tree / "yazilabilir")),         # yazma kökü: serbest
            call("bash", command="ls", cwd=str(tree / "baska")),                           # tanımsız klasör: harness reddeder + nasıl çözüleceği
            call("bash", command="python3 -c \"import urllib.request as u; u.urlopen('http://example.com', timeout=3)\" 2>&1 | tail -1; exit 1"))
        assert "kok-icerik" in r[0]["content"]
        assert r[1]["content"].count("[sandbox]") == 1 and "Operation not permitted" in r[1]["content"] and "salt okunur" in r[1]["content"]
        assert not (tree / "izinli" / "yeni.txt").exists() and (tree / "yazilabilir" / "yeni.txt").exists()
        assert r[3]["is_error"] and "Yazabileceği klasörler" in r[3]["content"] or "Okuyabileceği klasörler" in r[3]["content"]
        assert "erişebildiğin yerler" in r[3]["content"].lower() or "Erişebildiğin yerler" in r[3]["content"]
        assert str((tree / "izinli").resolve()) in r[3]["content"]
    finally:
        await root.dispose()


def test_sandbox_hint_texts():
    from harness.plugins.tool_shell import sandbox_hint
    assert sandbox_hint("ls: x: Operation not permitted", "/w (okuma+yazma)", True).startswith("\n[sandbox]")
    assert "/w (okuma+yazma)" in sandbox_hint("Operation not permitted", "/w (okuma+yazma)", True)
    assert "ağ kapalı" in sandbox_hint("Could not resolve host: x", "/w", False)
    assert sandbox_hint("Could not resolve host: x", "/w", True) == ""            # ağ açıksa ağ notu yok
    assert sandbox_hint("normal çıktı", "/w", False) == ""
