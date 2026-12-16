"""bash komutları için yol ön kontrolü (OS sandbox yokken yedek koruma).

Komut çalıştırılmadan önce metni incelenir; komutun dokunduğu her yol ajanın izinli köklerinden (çalışma dizini,
oturum/görev/profil klasörleri, altları dahil) birinde değilse komut **hiç başlatılmaz**. Sistem programları ve
kütüphaneleri (``/usr``, ``/bin``...) ile ``extra_read_paths`` yalnızca okunabilir; yazma yalnızca yazma köklerinde.

NE YAPAR
- Komut metnindeki yol benzeri her şeyi (``/…``, ``~``) tırnak, ``$(...)`` ve here-doc içi dahil tarar.
- Komutu ayrıştırıp (``shlex``) göreli yolları ``cd`` zincirini izleyerek çözer, ``..`` ve var olan sembolik bağlantıları
  (``realpath``) hesaba katar, yönlendirme hedeflerini ve yazan komutların (rm, mv, cp, touch, mkdir, tee, ln, sed -i...)
  hedeflerini **yazma** kökü olarak ister, glob'ları (``/e*/passwd``) açıp her eşleşmeyi denetler.
- Statik olarak denetlenemeyen yapıları reddeder: ``eval``, ``source``, iç içe ``sh -c``, kabuğa boru, ``sudo``, yol
  içeren ortam değişkenleri (``$HOME`` vb.), önek taşıyan ``$DEĞİŞKEN``/``{a,b}`` ile kurulan mutlak yollar.

NE YAPMAZ (bilinen sınırlar; bu bir güvenlik SINIRI değil, yedek bir korumadır)
- Yorumlayıcıların (python, node, perl, awk...) içinde hesaplanan yolları ya da çalışma dizinine yazılmış bir betiğin
  içini görmez; ``python -c "open('/etc/x')"`` gibi satır içi kod yalnızca metin olarak taranır.
- Programların kendi başına eriştiği yerleri (HOME altındaki önbellekler, yapılandırmalar) bilmez.
Gerçek bir sınır için sandbox (bwrap/Seatbelt) gerekir.
"""
from __future__ import annotations

import glob
import os
import re
import shlex
from collections.abc import Callable
from pathlib import Path

# Okunabilir sistem programları/kütüphaneleri (yazılamaz)
SYSTEM_READ = ("/usr", "/bin", "/sbin", "/lib", "/lib32", "/lib64", "/libx32", "/System", "/Library",
               "/opt/homebrew", "/opt/local")
DEV_RW = {"/dev/null", "/dev/stdout", "/dev/stderr", "/dev/tty"}
DEV_RO = {"/dev/zero", "/dev/urandom", "/dev/random", "/dev/stdin"}
DEV_FD = re.compile(r"^/dev/fd/\d+$")

# Metin düzeyinde güvenilir incelenemeyen yapılar
FORBIDDEN = [
    (re.compile(r"(?:^|[;&|(\n])\s*eval\b|\bxargs\s+eval\b"), "eval"),
    (re.compile(r"(?:^|[;&|(\n])\s*(?:source|\.)\s+\S"), "source / '.' ile betik yükleme"),
    (re.compile(r"(?:^|[;&|(\n])\s*exec\b"), "exec"),
    (re.compile(r"(?<![\w-])(?:ba|z|da|k)?sh\s+-[A-Za-z]*c\b"), "iç içe kabuk (sh -c)"),
    (re.compile(r"\|\s*(?:sudo\s+)?(?:ba|z|da|k)?sh\b"), "komutu kabuğa borulama"),
    (re.compile(r"(?<![\w./-])(?:sudo|su|doas)\s"), "yetki yükseltme (sudo/su)"),
    (re.compile(r"\$\{?(?:HOME|PWD|OLDPWD|TMPDIR|TMP|TEMP|XDG_[A-Z_]+)\b"), "yol içeren ortam değişkeni"),
]
URL = re.compile(r"[A-Za-z][A-Za-z0-9+.\-]*://[^\s\"'`]*")
# komut metninde yola benzeyen parçalar: sözcük başında /… ya da ~…
CANDIDATE = re.compile(r"""(?:^|(?<=[\s"'=(:,;|&<>`{\[]))(~[^\s"'`;|&<>()]*|/[^\s"'`;|&<>()]*)""", re.M)
HEREDOC = re.compile(r"<<-?\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\1")
ASSIGN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")

BOUNDARY = {";", "&&", "||", "|", "|&", "&", "\n", "(", ")"}
WRITE_OUT = {">", ">>", ">|", "&>", "&>>"}
READ_IN = {"<"}
WRITERS = {"rm", "rmdir", "mv", "touch", "mkdir", "tee", "truncate", "chmod", "chown", "chgrp", "unlink", "shred",
           "mkfifo"}
LAST_WRITES = {"cp", "install", "ln"}          # son argüman yazılır; öncekiler okunur


class GuardError(PermissionError):
    """Komut, ajanın izinli köklerinin dışına dokunuyor ya da güvenle incelenemiyor."""


def _split_heredocs(cmd: str) -> str:
    """Here-doc gövdelerini ayrıştırma metninden çıkarır (gövde yine de yol taramasına girer)."""
    lines, out, i = cmd.split("\n"), [], 0
    while i < len(lines):
        line = lines[i]
        out.append(line)
        tags = [m.group(2) for m in HEREDOC.finditer(line)]
        i += 1
        for tag in tags:
            while i < len(lines) and lines[i].strip() != tag:
                i += 1
            i += 1                                  # sonlandırıcı satırı da atla
    return "\n".join(out)


class Guard:
    def __init__(self, allowed: Callable[[Path, bool], bool], extra_read: list[str] | None = None,
                 home: str | None = None) -> None:
        self.allowed = allowed                      # (gerçek yol, yazma mı) → izinli mi
        self.system = [os.path.realpath(p) for p in (*SYSTEM_READ, *(extra_read or []))]
        self.home = home

    # ------------------------------------------------------------- yol kararı
    def _in_system(self, real: str) -> bool:
        return any(real == s or real.startswith(s.rstrip("/") + "/") for s in self.system)

    def permit(self, real: str, write: bool) -> bool:
        if real in DEV_RW or DEV_FD.match(real) or (not write and real in DEV_RO):
            return True
        if not write and self._in_system(real):
            return True
        return self.allowed(Path(real), write)

    @staticmethod
    def _nearest_existing(real: str) -> str:
        p = real
        while p and not os.path.lexists(p) and p != "/":
            p = os.path.dirname(p)
        return p or "/"

    def _fail(self, word: str, real: str, write: bool, loose: bool = False) -> GuardError:
        kind = "erişim" if loose else ("yazma" if write else "okuma")      # metinden bulunan adayın türü belli değil
        return GuardError(f"`{word}` ({real}) için {kind} izni yok")

    def check_path(self, word: str, write: bool, vcwd: str, *, loose: bool = False) -> None:
        """loose: komut metninden regex ile çıkarılmış aday (var olmayan, kök altındaki yolları yok say)."""
        w = word.rstrip(".,:;)]}'\"") if loose else word
        if not w:
            return
        # değişken/süslü parantez/glob: önek izinliyse ve kaçış (..) yoksa serbest, değilse reddet
        for ch, label in (("$", "değişken"), ("`", "komut yerine koyma"), ("{", "süslü parantez genişletmesi")):
            if ch in w:
                prefix = w.split(ch, 1)[0]
                base = os.path.realpath(os.path.expanduser(prefix)) if prefix.startswith(("/", "~")) else ""
                if ch == "{" and "," not in w and ".." not in w:
                    continue                                   # {} tek başına (find -exec {} gibi)
                if not base or base == "/" or ".." in w.split(ch, 1)[1] or not self.permit(base, write):
                    raise GuardError(f"`{w}`: {label} içeren yol statik olarak denetlenemiyor; açık yol yazın")
                return
        if any(c in w for c in "*?["):
            matches = glob.glob(os.path.expanduser(w) if w.startswith("~") else (w if os.path.isabs(w) else os.path.join(vcwd, w)))
            for m in matches[:200]:
                self.check_path(m, write, vcwd)
            if not matches:                                     # eşleşme yok: açık dizin önekini yine denetle
                head = re.split(r"[*?\[]", w, 1)[0]
                if head and head != "/":
                    self.check_path(os.path.dirname(head.rstrip("/")) or head, write, vcwd, loose=loose)
            return
        p = os.path.expanduser(w) if w.startswith("~") else w
        if not os.path.isabs(p):
            p = os.path.join(vcwd, p)
        real = os.path.realpath(p)
        if self.permit(real, write):
            return
        if not os.path.lexists(real):
            anc = self._nearest_existing(real)
            if loose and (anc == "/" or real.count("/") <= 1 and anc == "/"):
                return                                          # "/api/v1" gibi: kök altında olmayan yol, erişilemez
            if not write and anc == "/":
                return
            if self.permit(anc, write) and anc != "/":
                return
        raise self._fail(word, real, write, loose)

    # ------------------------------------------------------------- komut ayrıştırma
    def check(self, command: str, cwd: str) -> None:
        for rx, label in FORBIDDEN:
            if rx.search(command):
                raise GuardError(f"komut güvenle incelenemiyor ({label}); yol denetimi bu yapıyı desteklemiyor. "
                                 "Komutu basitleştirin ya da dosya araçlarını (read_file, write_file, grep...) kullanın")
        scan = URL.sub(" ", command)
        for m in CANDIDATE.finditer(scan):
            self.check_path(m.group(1), False, os.path.realpath(cwd), loose=True)
        text = _split_heredocs(command)
        try:
            lex = shlex.shlex(text, posix=True, punctuation_chars=";&|<>()\n")
            lex.whitespace_split = True
            lex.commenters = ""
            lex.whitespace = " \t\r"
            tokens = list(lex)
        except ValueError as exc:
            raise GuardError(f"komut ayrıştırılamadı ({exc}); tırnakları/parantezleri kontrol edin") from None
        vcwd = os.path.realpath(cwd)
        words: list[str] = []
        i = 0

        def flush() -> None:
            nonlocal vcwd
            if words:
                vcwd = self._segment(words[:], vcwd)
                words.clear()

        while i < len(tokens):
            t = tokens[i]
            if t in BOUNDARY or set(t) <= set(";&|()\n") and t not in WRITE_OUT:
                flush()
            elif t in WRITE_OUT or t.endswith(">") and t not in (">&",) and set(t) <= set("&>|"):
                if i + 1 < len(tokens):
                    self.check_path(tokens[i + 1], True, vcwd)
                i += 1
            elif t == ">&":
                if i + 1 < len(tokens) and not tokens[i + 1].lstrip("-").isdigit():
                    self.check_path(tokens[i + 1], True, vcwd)
                i += 1
            elif t in READ_IN:
                if i + 1 < len(tokens):
                    self.check_path(tokens[i + 1], False, vcwd)
                i += 1
            elif t in ("<<", "<<-", "<<<"):
                i += 1                                          # here-doc etiketi / here-string: yol değil
            else:
                words.append(t)
            i += 1
        flush()

    def _segment(self, words: list[str], vcwd: str) -> str:
        while words and ASSIGN.match(words[0]):
            words.pop(0)
        if not words:
            return vcwd
        cmd, args = os.path.basename(words[0]), words[1:]
        if "/" in words[0] or words[0].startswith("~"):
            self.check_path(words[0], False, vcwd)             # komutun kendisi yol ise (./x.sh, /usr/bin/env)
        if cmd in ("cd", "pushd"):
            targets = [a for a in args if not a.startswith("-")]
            target = targets[0] if targets else (self.home or "~")
            if target == "-":
                return vcwd
            self.check_path(target, False, vcwd)
            real = os.path.realpath(os.path.expanduser(target) if target.startswith("~") else os.path.join(vcwd, target))
            return real        # henüz oluşturulmamış (mkdir -p a/b && cd a/b) klasör de izinliyse sanal olarak izlenir
        if cmd == "dd":
            for a in args:
                if a.startswith(("of=", "if=")):
                    self.check_path(a.split("=", 1)[1], a.startswith("of="), vcwd)
            return vcwd
        in_place = cmd in ("sed", "perl", "ruby") and any(a.startswith("-") and "i" in a.lstrip("-") and not a.startswith("--")
                                                          for a in args)
        pathargs = [a for a in args if not a.startswith("-")]
        for idx, a in enumerate(pathargs):
            if not self._looks_like_path(a, vcwd):
                continue
            write = cmd in WRITERS or in_place or (cmd in LAST_WRITES and idx == len(pathargs) - 1 and len(pathargs) > 1)
            self.check_path(a, write, vcwd)
        for a in args:                                          # --opt=/yol
            if a.startswith("--") and "=" in a:
                v = a.split("=", 1)[1]
                if self._looks_like_path(v, vcwd):
                    self.check_path(v, False, vcwd)
        return vcwd

    @staticmethod
    def _looks_like_path(a: str, vcwd: str) -> bool:
        if "://" in a:
            return False
        if a.startswith(("/", "~", ".")) or "/" in a or a == "..":
            return True
        return os.path.lexists(os.path.join(vcwd, a))           # düz ad ama var olan bir dosya/bağlantı olabilir
