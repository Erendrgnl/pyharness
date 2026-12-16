"""bash yol ön koruması (OS sandbox yokken): izinli köklerin dışına dokunan komut hiç başlatılmaz."""
from __future__ import annotations

import os
import sys

import pytest
import yaml
from fake_llm import call, text
from harness.app import build
from harness.pathguard import Guard, GuardError

from conftest import CONFIG, make_link


@pytest.fixture
def env(tmp_path):
    """ws (yazılabilir, cwd), izinli (yazılabilir), ro (salt okunur), baska (tanımsız), ws/kisayol → baska,
    home/ornek (ev dizini; tanımsız)."""
    base = tmp_path.resolve()
    for d in ("ws/sub", "izinli/alt", "baska", "ro", "home/ornek/.ssh", "home/ornek/Documents"):
        (base / d).mkdir(parents=True)
    (base / "ws" / "a.txt").write_text("ok", encoding="utf-8")
    (base / "izinli" / "alt" / "b.txt").write_text("ok", encoding="utf-8")
    (base / "baska" / "g.txt").write_text("GIZLI", encoding="utf-8")
    (base / "ro" / "x.txt").write_text("ok", encoding="utf-8")
    make_link(base / "ws" / "kisayol", base / "baska")
    roots = [(os.path.normcase(str(base / d)), w) for d, w in (("ws", True), ("izinli", True), ("ro", False))]

    def allowed(p, write):
        s = os.path.normcase(str(p))
        return any((s == r or s.startswith(r + os.sep)) and (w or not write) for r, w in roots)

    return base, Guard(allowed, extra_read=[], home=str(base / "home" / "ornek")), str(base / "ws")


# "@" test kökü olur. Windows'ta C:/Users/... biçiminde (bash tırnaksız ters eğik çizgiyi kaçış sayar)
def passes(env, cmd):
    base, guard, ws = env
    guard.check(cmd.replace("@", base.as_posix()), ws)


def blocked(env, cmd, match=None):
    base, guard, ws = env
    with pytest.raises(GuardError, match=match):
        guard.check(cmd.replace("@", base.as_posix()), ws)


OK = [
    "ls -la", "cat a.txt", "echo merhaba > out.txt", "mkdir -p sub/x && cd sub/x && touch f && ls ..", "python3 -c 'print(1)'",
    "cat @/izinli/alt/b.txt", "ls ../izinli/alt", "grep -r 'foo' .", "sed 's/a/b/g' a.txt", "sed -i 's/a/b/' a.txt",
    "curl -s https://example.com/api/v1/x -o out.json", 'grep -rn "/api/v1" .', "find . -name '*.py' | head",
    "python3 -m venv .rapor_env", "/usr/bin/env python3 --version", "cat a.txt | wc -l 2>/dev/null", "ls /usr/bin | head -2",
    "echo $(date)", "date +%d/%m/%Y", "cat <<'EOF' > r.md\n# Rapor\n/api/v1 ve 1/2\nEOF", "for f in *.txt; do echo $f; done",
    "git status 2>&1 | head", "echo 'a/b' | awk -F/ '{print $2}'", "python3 - <<'EOF'\nprint('selam')\nEOF", "cp a.txt sub/b.txt",
    "cp @/ro/x.txt .", "wc -l < a.txt", "x=5; echo $((x/2))", "true && echo done || echo fail", "./betik.sh arg",
    "cd sub && cd .. && ls", "cat a.txt >> sub/log.txt 2>&1", "ls -la | head -3 > /dev/null", "echo hata >&2", "head -c 10 /dev/urandom | wc -c",
]

BLOCKED = [
    "cat /etc/hosts", "cat @/baska/g.txt", "ls ..", "cd / && ls", "cat ../baska/g.txt", "cat ~/.ssh/id_rsa", "cd ~", "cd",
    "echo x > /tmp/zz", "rm -rf @/home/ornek/x", "find / -name x", "cat $(echo /etc/passwd)", "cat `echo /etc/passwd`",
    "cat /e*/passwd", "cat /{etc,var}/passwd", "cat $HOME/.zshrc", "eval 'cat /etc/passwd'", "bash -c 'cat /etc/passwd'",
    "echo hi | sh", "sudo ls", "source ~/.bashrc", "cat kisayol/g.txt", "touch @/ro/new.txt", "rm @/ro/x.txt", "mv a.txt @/baska/",
    "ln -s @/home/ornek/.ssh evil", "cp a.txt /usr/local/bin/x", "python3 -c \"open('/etc/passwd').read()\"", "cat a.txt > /etc/x",
    "cd ../baska && cat g.txt", "ls @/home/ornek/Documents", "dd if=/dev/zero of=/etc/x", "tar -xf a.tar -C /etc", "cat a.txt 2>/etc/log",
    'echo "@/home/ornek/.ssh"', "sed -i 's/a/b/' /etc/hosts", "cat 'kapanmamis", "cat @/izinli/../baska/g.txt", "ls kisayol",
    "cp @/baska/g.txt .", "cat a.txt | tee /etc/x", "xargs eval", "x=/etc; cat $x/passwd", "ls ~root",
]


@pytest.mark.parametrize("cmd", OK)
def test_allowed_commands_pass(env, cmd):
    passes(env, cmd)


@pytest.mark.parametrize("cmd", BLOCKED)
def test_commands_touching_outside_paths_are_blocked(env, cmd):
    blocked(env, cmd)


def test_write_roots_and_read_only_roots(env):
    blocked(env, "touch @/ro/new.txt", "yazma")                  # salt okunur kökte yazma
    blocked(env, "echo x > @/ro/y.txt")
    passes(env, "cat @/ro/x.txt")                                 # okuma serbest
    passes(env, "touch @/izinli/alt/yeni.txt")                    # yazma köküne alt klasör
    blocked(env, "cp a.txt @/ro/")                                # cp: son argüman yazılır
    passes(env, "cp @/ro/x.txt .")                                # cp: kaynak okunur


def test_virtual_cd_tracking_and_symlink_resolution(env):
    base, guard, ws = env
    blocked(env, "cd kisayol && cat g.txt")                       # sembolik bağlantı izlenip dışarı çıkılıyor
    blocked(env, "mkdir -p x && cd x && cd ../.. && ls")          # cd zinciri dışarı taşıyor
    passes(env, "mkdir -p x/y && cd x/y && echo 1 > f && ls ../..")


def test_error_message_names_the_path_and_guard_is_not_confused_by_urls(env):
    base, guard, ws = env
    with pytest.raises(GuardError, match="/etc/hosts"):
        guard.check("cat /etc/hosts", ws)
    passes(env, "curl -sL https://github.com/x/y/releases/download/v1/a.tar.gz -o a.tar.gz")
    passes(env, "pip install --index-url https://pypi.org/simple requests")


def test_extra_read_paths_are_readable_but_not_writable(env, tmp_path):
    base, guard, ws = env
    extra = tmp_path / "araclar"
    extra.mkdir()
    (extra / "python").write_text("x", encoding="utf-8")
    g = Guard(guard.allowed, extra_read=[str(extra)], home=None)
    g.check(f"{extra.as_posix()}/python --version", ws)
    with pytest.raises(GuardError, match="yazma"):
        g.check(f"touch {extra.as_posix()}/yeni", ws)


def test_known_gaps_are_explicit(env):
    """Bu bir güvenlik sınırı DEĞİL: yorumlayıcının içinde hesaplanan yollar görülmez (docs/permissions.md ve pathguard.py'de belgelenmiş)."""
    passes(env, "python3 -c \"open(chr(47)+'etc/hosts').read()\"")
    passes(env, "echo \"import os; os.listdir(chr(47))\" > s.py && python3 s.py")


# ------------------------------------------------- Windows (Git Bash) yol biçimleri
windows_only = pytest.mark.skipif(sys.platform != "win32", reason="Windows yol biçimleri")


def _mount(p) -> str:
    """C:\\x\\y → /c/x/y (Git Bash sürücü bağlama noktası)."""
    s = p.as_posix()
    return "/" + s[0].lower() + s[2:]


@windows_only
def test_windows_path_forms_are_checked(env):
    base, guard, ws = env
    m = _mount(base)
    passes(env, f"cat {m}/ws/a.txt")                              # /c/... biçimi
    passes(env, f"cat '{base}\\ws\\a.txt'")                       # tırnaklı C:\... biçimi
    passes(env, f"cat {m}/izinli/alt/b.txt && touch {m}/izinli/alt/yeni.txt")
    passes(env, f"cat {base.as_posix().upper()}/WS/A.TXT")                  # büyük/küçük harf duyarsız
    passes(env, "git commit -m 'cmd ve powershell ayrıştırma düzeltmesi'")       # komut konumunda değil
    passes(env, "cat <<'EOF' > a.html\n<script src=\"//cdn.ornek.com/a.js\"></script>\n// yorum\nEOF")
    for cmd in [f"cat {m}/baska/g.txt", f"cat '{base}\\baska\\g.txt'", f"touch {m}/ro/yeni.txt",
                f"cd {m}/baska && cat g.txt", "cat /c/Windows/../Users/x/.ssh/id_rsa", "echo x > /c/Windows/x.txt", "ls /c/", "cd /c", "cat C:/Users/kimse/.ssh/id_rsa",
                "cmd /c type a.txt", "cmd.exe //c dir", "powershell -c ls", "ls && pwsh -c ls", "wsl cat /etc/passwd",
                "xargs cmd /c echo", "cat $USERPROFILE/x", "cat ${APPDATA}/x", "cat //sunucu/paylasim/x",
                "cat '\\\\sunucu\\paylasim\\x'", "ls /proc", "cat /proc/self/environ", "cat /dev/sda"]:
        with pytest.raises(GuardError):
            guard.check(cmd, ws)


# ------------------------------------------------- aracın içinde (sandbox none): uçtan uca
async def make_app(tmp_path, fake_llm, sandbox):
    data = tmp_path / "data"
    data.mkdir(parents=True)
    cfg = yaml.safe_load(CONFIG)
    cfg["agent"]["max_steps"] = 30
    cfg["sandbox"] = sandbox
    (data / "config.yaml").write_text(yaml.safe_dump(cfg), encoding="utf-8")
    root, _ = await build(data, extra_services={"llm_transport": fake_llm.transport})
    user = await root.services["auth"].create_user("ayse", "parola1234", "user")
    return root, user


def results(agent):
    return [e["data"] for e in agent.session.events if e["type"] == "tool/result"]


async def test_bash_tool_guard_for_unattended_and_interactive_agents(tmp_path, fake_llm):
    (tmp_path / "disarida").mkdir()
    (tmp_path / "disarida" / "g.txt").write_text("GIZLI-ICERIK", encoding="utf-8")
    root, user = await make_app(tmp_path / "a", fake_llm, {"mode": "none"})
    try:
        assert root.services["shell"].sandbox.confined is False and root.settings.sandbox.path_guard is True
        for origin in ("schedule", "web"):
            agent = await root.services["agents"].create(user["id"], origin=origin, mode="auto")
            fake_llm.script = [call("bash", command="echo merhaba > cikti.txt && cat cikti.txt"),
                               call("bash", command=f"cat {tmp_path.as_posix()}/disarida/g.txt"),
                               call("bash", command="cat ../../../../etc/hosts"),
                               call("bash", command="ls /"),
                               call("bash", command="mkdir -p proje/alt && cd proje/alt && echo ok > f.txt && ls"),
                               text("bitti")]
            await agent.run("dene", timeout=20)
            r = results(agent)
            assert "merhaba" in r[0]["content"] and not r[0]["is_error"]
            assert all(r[i]["is_error"] and "Komut çalıştırılmadı (yol denetimi)" in r[i]["content"] for i in (1, 2, 3))
            assert "GIZLI-ICERIK" not in "".join(x["content"] for x in r)
            assert "erişebileceğin" not in r[1]["content"] and "Yalnızca şu yerlere dokunabilirsin" in r[1]["content"]
            assert str(agent.workspace) in r[1]["content"]                                   # erişebildiği yerler söyleniyor
            assert "f.txt" in r[4]["content"] and (agent.workspace / "proje" / "alt" / "f.txt").exists()
    finally:
        await root.dispose()


async def test_bash_tool_guard_honours_task_and_profile_paths(tmp_path, fake_llm):
    (tmp_path / "proje" / "alt").mkdir(parents=True)
    (tmp_path / "proje" / "alt" / "veri.txt").write_text("proje-icerik", encoding="utf-8")
    (tmp_path / "baska").mkdir()
    root, user = await make_app(tmp_path / "a", fake_llm, {"mode": "none"})
    try:
        agent = await root.services["agents"].create(user["id"], origin="schedule", mode="auto")
        agent.extra_roots = [{"path": str(tmp_path / "proje"), "write": False}]
        fake_llm.script = [call("bash", command=f"cat {tmp_path.as_posix()}/proje/alt/veri.txt"),
                           call("bash", command=f"echo x > {tmp_path.as_posix()}/proje/yeni.txt"),            # okuma kökünde yazma
                           call("bash", command=f"cat {tmp_path.as_posix()}/baska/x"),
                           call("bash", command="cd " + (tmp_path / "proje" / "alt").as_posix() + " && cat veri.txt"), text("bitti")]
        await agent.run("dene", timeout=20)
        r = results(agent)
        assert "proje-icerik" in r[0]["content"] and r[1]["is_error"] and "yazma" in r[1]["content"] and r[2]["is_error"]
        assert "proje-icerik" in r[3]["content"] and not (tmp_path / "proje" / "yeni.txt").exists()
        sub = await root.services["agents"].create(user["id"], origin="parent", parent=agent, mode="auto")
        sub.interactive = False
        fake_llm.script = [call("bash", command=f"cat {tmp_path.as_posix()}/proje/alt/veri.txt"), call("bash", command=f"cat {tmp_path.as_posix()}/baska/x"), text("x")]
        await sub.run("dene", timeout=20)
        r = results(sub)
        assert "proje-icerik" in r[0]["content"] and r[1]["is_error"]                           # alt ajan da aynı kökler
    finally:
        await root.dispose()


async def test_guard_can_be_turned_off_and_is_skipped_when_sandboxed(tmp_path, fake_llm):
    (tmp_path / "d").mkdir()
    (tmp_path / "d" / "g.txt").write_text("DIS-ICERIK", encoding="utf-8")
    root, user = await make_app(tmp_path / "a", fake_llm, {"mode": "none", "path_guard": False})
    try:
        agent = await root.services["agents"].create(user["id"], origin="web", mode="auto")       # etkileşimli: kısıtsız çalışır
        fake_llm.script = [call("bash", command=f"cat {tmp_path.as_posix()}/d/g.txt"), text("x")]
        await agent.run("dene", timeout=20)
        assert "DIS-ICERIK" in results(agent)[0]["content"]
    finally:
        await root.dispose()
