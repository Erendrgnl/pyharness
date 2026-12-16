"""Kullanıcıya özel beceriler / skill'ler (ctx.skills).

Bir skill, ``SKILL.md`` (frontmatter'da ``name`` ve ``description``) ve isteğe bağlı yardımcı metin
dosyalarından oluşan bir klasördür; Claude skill biçimiyle uyumludur. Her kullanıcının skill'leri
çalışma dizinlerinin dışında tutulur (``<data>/skills_users/<kullanıcı_id>/<skill>/``, izin 0700/0600):
ajanın dosya araçları bunlara yazamaz. Ortak (yönetici) skill yoktur.

Ajan skill'leri kademeli görür: sistem promptuna yalnızca açık skill'lerin ``ad: açıklama`` satırı
girer; içeriği ``skill_read`` ile gerektiğinde okur. Bir skill ajana şu koşullarla görünür (görünmeyen
skill okunamaz da):

1. skill sahibine aittir,
2. oturumda etkindir: kullanıcı düzeyindeki aç/kapa (``enabled``, varsayılan açık), oturum düğmesiyle
   ya da ajanın ``request_skill`` aracıyla (onay) ezilebilir (oturum günlüğüne ``skills/set`` yazılır),
3. ya da ajanın alt ajan profili bu skill'i listeler (Alt ajan erişimi): profil kalıcı bir izindir; ebeveyn oturumda
   skill'in açık olmasına ya da oturum ezmesine bakılmaz (ör. zamanlanmış görevin ana oturumunda alt ajan skill'i
   görür). Skill'in genel anahtarı (``enabled``) ana şalterdir: kapalıysa profil izni de işlemez. Profilsiz (genel)
   alt ajanlar skill görmez.

v1'de skill'ler yalnızca metindir: dosyalar çalıştırılmaz, yalnızca ``skill_read`` ile okunur.
"""
from __future__ import annotations

import base64
import binascii
import io
import json
import logging
import os
import re
import shutil
import zipfile
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any

import yaml
from pydantic import BaseModel, Field

from harness.diffutil import changes
from harness.plugins.gateway import RpcError
from harness.plugins.tools import ToolExecution, add_tool, tool

name = "skills"
inject = ("tools", "system_prompt", "sessions", "approval", "agents", "gateway")
log = logging.getLogger("harness.skills")

ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")
PATH_PART = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]*$")
TEXT_EXT = {".md", ".txt", ".json", ".yaml", ".yml", ".csv", ".toml", ".xml", ".html", ".css",
            ".py", ".sh", ".js", ".ts"}
MAX_DESC = 500
MAX_FILE = 100_000
MAX_FILES = 30
MAX_TOTAL = 1_000_000
MAX_ZIP = 2_000_000
LIST_DESC = 300
CHOICES = [{"id": "allow", "label": "İzin ver", "primary": True}, {"id": "deny", "label": "Reddet", "danger": True}]


class Config(BaseModel):
    max_skills_per_user: int = Field(100, ge=1)
    max_listed: int = Field(50, ge=1)      # sistem promptuna girecek en fazla skill satırı


def root_of(agent):
    while agent.parent is not None:
        agent = agent.parent
    return agent


def slugify(text: str) -> str:
    s = re.sub(r"[^a-z0-9_-]+", "-", text.strip().lower()).strip("-_")
    return s[:40]


def check_id(sid: Any) -> str:
    if not isinstance(sid, str) or not ID_RE.match(sid):
        raise ValueError("skill adı küçük harf/rakam ile başlamalı; yalnızca a-z, 0-9, - ve _ (en çok 40 karakter)")
    return sid


def check_path(path: Any) -> str:
    if not isinstance(path, str) or not path or len(path) > 120 or path.startswith("/") or "\\" in path:
        raise ValueError(f"geçersiz dosya yolu: {path!r}")
    parts = path.split("/")
    if len(parts) > 4 or any(not PATH_PART.match(p) or p in (".", "..") for p in parts):
        raise ValueError(f"geçersiz dosya yolu: {path!r}")
    if path == "SKILL.md":
        raise ValueError("SKILL.md ayrıca düzenlenir")
    if PurePosixPath(path).suffix.lower() not in TEXT_EXT:
        raise ValueError(f"yalnızca metin dosyaları eklenebilir ({', '.join(sorted(TEXT_EXT))}): {path}")
    return path


def parse_skill_md(text: str) -> tuple[dict[str, Any], str]:
    """Frontmatter ve gövde. Frontmatter yoksa ({}, metin)."""
    m = re.match(r"\A---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|\Z)(.*)\Z", text, re.S)
    if not m:
        return {}, text
    try:
        meta = yaml.safe_load(m.group(1)) or {}
    except yaml.YAMLError:
        return {}, text
    return (meta if isinstance(meta, dict) else {}), m.group(2).lstrip("\n")


def build_skill_md(sid: str, description: str, body: str) -> str:
    head = yaml.safe_dump({"name": sid, "description": description}, allow_unicode=True,
                          default_flow_style=False, width=10_000).strip()
    return f"---\n{head}\n---\n\n{body.strip()}\n"


def validate(sid: str, description: Any, body: Any, files: dict[str, str]) -> tuple[str, str]:
    check_id(sid)
    if not isinstance(description, str) or not description.strip():
        raise ValueError("açıklama (description) gerekli: ajan skill'i bu satırdan tanır")
    description = " ".join(description.split())
    if len(description) > MAX_DESC:
        raise ValueError(f"açıklama en fazla {MAX_DESC} karakter olabilir")
    if not isinstance(body, str) or not body.strip():
        raise ValueError("skill içeriği boş olamaz")
    if len(body.encode()) > MAX_FILE:
        raise ValueError(f"SKILL.md en fazla {MAX_FILE // 1000} KB olabilir")
    if len(files) > MAX_FILES:
        raise ValueError(f"en fazla {MAX_FILES} yardımcı dosya olabilir")
    total = len(body.encode())
    for p, c in files.items():
        check_path(p)
        if not isinstance(c, str):
            raise ValueError(f"dosya içeriği metin olmalı: {p}")
        n = len(c.encode())
        if n > MAX_FILE:
            raise ValueError(f"{p}: en fazla {MAX_FILE // 1000} KB")
        total += n
    if total > MAX_TOTAL:
        raise ValueError(f"bir skill en fazla {MAX_TOTAL // 1000} KB olabilir")
    return description, body.strip()


@dataclass
class Skill:
    id: str
    description: str
    body: str
    files: dict[str, str]

    @property
    def size(self) -> int:
        return len(self.body.encode()) + sum(len(c.encode()) for c in self.files.values())


# ------------------------------------------------------------ kullanıcı dosyaları
class UserStore:
    """``<root>/<uid>/<skill>/SKILL.md`` + ``<root>/<uid>/_state.json`` (aç/kapa ve alt ajan haritası)."""

    def __init__(self, root) -> None:
        self.root = root
        self._cache: dict[int, dict[str, Skill]] = {}
        self._state: dict[int, dict[str, Any]] = {}

    def _udir(self, uid: int):
        return self.root / str(int(uid))

    def _mkdirs(self, uid: int) -> None:
        for d in (self.root, self._udir(uid)):
            d.mkdir(parents=True, exist_ok=True)
            os.chmod(d, 0o700)

    @staticmethod
    def _write(path, text: str) -> None:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)

    # --- skill'ler
    def _read(self, d) -> Skill | None:
        try:
            meta, body = parse_skill_md((d / "SKILL.md").read_text(encoding="utf-8"))
            files: dict[str, str] = {}
            for p in sorted(d.rglob("*")):
                if p.is_symlink() or not p.is_file():
                    continue
                rel = p.relative_to(d).as_posix()
                if rel == "SKILL.md":
                    continue
                try:
                    files[check_path(rel)] = p.read_text(encoding="utf-8")
                except (ValueError, UnicodeDecodeError):
                    continue
            desc = meta.get("description")
            return Skill(d.name, " ".join(str(desc).split()) if desc else "", body.strip(), files)
        except (OSError, UnicodeDecodeError):
            return None

    def skills(self, uid: int) -> dict[str, Skill]:
        if uid not in self._cache:
            out: dict[str, Skill] = {}
            u = self._udir(uid)
            if u.is_dir():
                for d in sorted(u.iterdir()):
                    if d.is_dir() and not d.is_symlink() and ID_RE.match(d.name):
                        s = self._read(d)
                        if s is not None:
                            out[s.id] = s
                        else:
                            log.warning("skill okunamadı: %s", d)
            self._cache[uid] = out
        return self._cache[uid]

    def get(self, uid: int, sid: Any) -> Skill | None:
        return self.skills(uid).get(sid) if isinstance(sid, str) else None

    def put(self, uid: int, skill: Skill) -> None:
        self._mkdirs(uid)
        final = self._udir(uid) / skill.id
        tmp = self._udir(uid) / f".{skill.id}.tmp"
        shutil.rmtree(tmp, ignore_errors=True)
        tmp.mkdir(mode=0o700)
        self._write(tmp / "SKILL.md", build_skill_md(skill.id, skill.description, skill.body))
        for rel, content in skill.files.items():
            target = tmp / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            os.chmod(target.parent, 0o700)
            self._write(target, content)
        shutil.rmtree(final, ignore_errors=True)
        os.replace(tmp, final)
        self.skills(uid)[skill.id] = skill

    def delete(self, uid: int, sid: str) -> None:
        shutil.rmtree(self._udir(uid) / sid, ignore_errors=True)
        self.skills(uid).pop(sid, None)
        st = self.state(uid)
        st["enabled"].pop(sid, None)
        for n, ids in list(st["profiles"].items()):
            left = [i for i in ids if i != sid]
            if left:
                st["profiles"][n] = left
            else:
                del st["profiles"][n]
        self._save_state(uid)

    # --- durum
    def state(self, uid: int) -> dict[str, Any]:
        if uid not in self._state:
            st: dict[str, Any] = {"enabled": {}, "profiles": {}}
            p = self._udir(uid) / "_state.json"
            if p.exists():
                try:
                    raw = json.loads(p.read_text(encoding="utf-8"))
                    st["enabled"] = {k: bool(v) for k, v in (raw.get("enabled") or {}).items()}
                    st["profiles"] = {k: list(v) for k, v in (raw.get("profiles") or {}).items()}
                except (OSError, ValueError, AttributeError, TypeError):
                    log.warning("skill durum dosyası okunamadı: %s", p)
            self._state[uid] = st
        return self._state[uid]

    def _save_state(self, uid: int) -> None:
        self._mkdirs(uid)
        p = self._udir(uid) / "_state.json"
        tmp = p.with_suffix(".tmp")
        self._write(tmp, json.dumps(self._state[uid], ensure_ascii=False, indent=2))
        os.replace(tmp, p)

    def enabled(self, uid: int, sid: str) -> bool:
        return self.state(uid)["enabled"].get(sid, True)

    def set_enabled(self, uid: int, sid: str, value: bool) -> None:
        self.state(uid)["enabled"][sid] = value
        self._save_state(uid)

    def profiles(self, uid: int) -> dict[str, list[str]]:
        return self.state(uid)["profiles"]

    def set_profile(self, uid: int, profile: str, ids: list[str]) -> None:
        st = self.state(uid)
        if ids:
            st["profiles"][profile] = list(dict.fromkeys(ids))
        else:
            st["profiles"].pop(profile, None)
        self._save_state(uid)


# ------------------------------------------------------------------- servis
class SkillService:
    def __init__(self, ctx, config: Config) -> None:
        self.ctx = ctx
        self.config = config
        self.store = UserStore(ctx.data_dir / "skills_users")

    # --- tanım yönetimi
    def summary(self, uid: int, s: Skill) -> dict[str, Any]:
        return {"id": s.id, "description": s.description, "enabled": self.store.enabled(uid, s.id),
                "files": sorted(s.files), "size": s.size}

    def list_skills(self, uid: int) -> list[dict[str, Any]]:
        return [self.summary(uid, s) for s in self.store.skills(uid).values()]

    def get(self, uid: int, sid: str) -> dict[str, Any]:
        s = self.store.get(uid, sid)
        if s is None:
            raise ValueError(f"skill yok: {sid}")
        return {**self.summary(uid, s), "body": s.body, "contents": dict(s.files)}

    async def save(self, uid: int, data: Any, *, new_only: bool = False, enabled: bool | None = None) -> dict[str, Any]:
        if not isinstance(data, dict):
            raise ValueError("geçersiz skill tanımı")
        sid = check_id(data.get("id"))
        old = self.store.get(uid, sid)
        if old is not None and new_only:
            raise ValueError(f"'{sid}' zaten tanımlı")
        if old is None and len(self.store.skills(uid)) >= self.config.max_skills_per_user:
            raise ValueError(f"en fazla {self.config.max_skills_per_user} skill tanımlanabilir")
        files = data.get("files")
        files = dict(old.files) if files is None and old else dict(files or {})
        desc, body = validate(sid, data.get("description"), data.get("body"), files)
        self.store.put(uid, Skill(sid, desc, body, files))
        if enabled is not None:
            self.store.set_enabled(uid, sid, enabled)
        await self.ctx.emit("skills/changed", uid)
        return self.summary(uid, self.store.get(uid, sid))

    async def put_file(self, uid: int, sid: str, path: str, content: str) -> None:
        s = self.store.get(uid, sid)
        if s is None:
            raise ValueError(f"skill yok: {sid}")
        await self.save(uid, {"id": sid, "description": s.description, "body": s.body,
                              "files": {**s.files, check_path(path): content}})

    async def delete_file(self, uid: int, sid: str, path: str) -> None:
        s = self.store.get(uid, sid)
        if s is None or path not in s.files:
            raise ValueError(f"dosya yok: {path}")
        await self.save(uid, {"id": sid, "description": s.description, "body": s.body,
                              "files": {p: c for p, c in s.files.items() if p != path}})

    async def remove(self, uid: int, sid: str) -> None:
        if self.store.get(uid, sid) is None:
            raise ValueError(f"skill yok: {sid}")
        self.store.delete(uid, sid)
        for a in self.ctx.agents.agents.values():
            if a.parent is None and a.session.owner_id == uid:
                a.skills_over.pop(sid, None)
        await self.ctx.emit("skills/changed", uid)

    async def set_enabled(self, uid: int, sid: str, enabled: bool) -> None:
        if self.store.get(uid, sid) is None:
            raise ValueError(f"skill yok: {sid}")
        self.store.set_enabled(uid, sid, enabled)
        await self.ctx.emit("skills/changed", uid)

    def set_profile(self, uid: int, profile: str, ids: list[str]) -> None:
        bad = [i for i in ids if self.store.get(uid, i) is None]
        if bad:
            raise ValueError(f"skill yok: {', '.join(bad)}")
        self.store.set_profile(uid, profile, ids)

    async def import_zip(self, uid: int, data_b64: str, sid: str | None = None) -> dict[str, Any]:
        try:
            raw = base64.b64decode(data_b64, validate=True)
        except (binascii.Error, ValueError):
            raise ValueError("geçersiz dosya verisi") from None
        if len(raw) > MAX_ZIP:
            raise ValueError(f"zip en fazla {MAX_ZIP // 1_000_000} MB olabilir")
        try:
            zf = zipfile.ZipFile(io.BytesIO(raw))
        except zipfile.BadZipFile:
            raise ValueError("geçerli bir zip dosyası değil") from None
        entries = [i for i in zf.infolist() if not i.is_dir()
                   and not i.filename.startswith("__MACOSX/") and PurePosixPath(i.filename).name != ".DS_Store"]
        for i in entries:
            if (i.external_attr >> 16) & 0o170000 == 0o120000:
                raise ValueError(f"sembolik bağlantı kabul edilmez: {i.filename}")
        if sum(i.file_size for i in entries) > MAX_TOTAL * 3:
            raise ValueError("zip içeriği çok büyük")
        roots = [i for i in entries if PurePosixPath(i.filename).name == "SKILL.md"
                 and len(PurePosixPath(i.filename).parts) <= 2]
        if len(roots) != 1:
            raise ValueError("zip tam bir SKILL.md içermeli (kökte ya da tek bir klasörün içinde)")
        prefix = str(PurePosixPath(roots[0].filename).parent)
        prefix = "" if prefix == "." else prefix + "/"
        meta, body = parse_skill_md(zf.read(roots[0]).decode("utf-8", "replace"))
        sid = sid or slugify(str(meta.get("name") or prefix.strip("/") or ""))
        files: dict[str, str] = {}
        skipped: list[str] = []
        for i in entries:
            if i is roots[0] or not i.filename.startswith(prefix):
                continue
            rel = i.filename[len(prefix):]
            try:
                check_path(rel)
                if i.file_size > MAX_FILE:
                    raise ValueError("büyük")
                files[rel] = zf.read(i).decode("utf-8")
            except (ValueError, UnicodeDecodeError):
                skipped.append(rel)
        desc = meta.get("description")
        res = await self.save(uid, {"id": sid, "description": str(desc or ""), "body": body, "files": files},
                              new_only=True)
        return {**res, "skipped": skipped}

    # --- oturum izinleri
    def load(self, agent) -> None:
        agent.skills_over = {}
        if agent.parent is not None:
            return
        for ev in agent.session.events:
            if ev["type"] == "skills/set":
                agent.skills_over[ev["data"]["skill"]] = bool(ev["data"]["active"])

    def effective(self, agent, uid: int, sid: str) -> bool:
        """Kök oturumda skill etkin mi (kullanıcı düzeyi + oturum ezmesi)."""
        if self.store.get(uid, sid) is None:
            return False
        return getattr(root_of(agent), "skills_over", {}).get(sid, self.store.enabled(uid, sid))

    def can_use(self, agent, uid: int, sid: Any) -> bool:
        if not isinstance(sid, str) or agent.session.owner_id != uid or self.store.get(uid, sid) is None:
            return False
        profile = getattr(agent, "profile", None)
        if profile and sid in self.store.profiles(uid).get(profile["name"], []):
            return self.store.enabled(uid, sid)      # profil izni kalıcıdır: ebeveyn/oturum durumundan bağımsız
        if agent.parent is None:
            return self.effective(agent, uid, sid)   # ana oturum: genel anahtar + oturum ezmesi
        return False                                 # profilsiz ya da profilde olmayan alt ajan

    def visible_skills(self, agent) -> list[Skill]:
        uid = agent.session.owner_id
        return [s for s in self.store.skills(uid).values() if self.can_use(agent, uid, s.id)]

    async def set_session(self, agent, sid: str, active: bool, *, by: str) -> None:
        root = root_of(agent)
        uid = root.session.owner_id
        if self.store.get(uid, sid) is None:
            raise ValueError(f"skill yok: {sid}")
        prev = root.skills_over.get(sid)
        if prev != active and not (prev is None and self.effective(root, uid, sid) == active):
            root.skills_over[sid] = active
            await self.ctx.sessions.append(root.session, "skills/set", {"skill": sid, "active": active, "by": by})
        await self.ctx.emit("skills/changed", uid)

    def session_view(self, agent) -> list[dict[str, Any]]:
        root = root_of(agent)
        uid = root.session.owner_id
        return [{"id": s.id, "description": s.description, "user_enabled": self.store.enabled(uid, s.id),
                 "active": self.effective(root, uid, s.id), "overridden": s.id in root.skills_over}
                for s in self.store.skills(uid).values()]


# ------------------------------------------------------------- ajan araçları
@tool(description="Bu oturumda ajanın kullanabildiği skill'leri (becerileri) ve kapalı olanları listeler.", read_only=True)
async def skill_list(ex: ToolExecution) -> Any:
    svc: SkillService = ex.agent.ctx.skills
    uid = ex.agent.session.owner_id
    seen = {s.id for s in svc.visible_skills(ex.agent)}
    out: dict[str, Any] = {"açık": [{"ad": s.id, "açıklama": s.description, "ek dosyalar": sorted(s.files)}
                                    for s in svc.visible_skills(ex.agent)]}
    if ex.agent.parent is None and ex.agent.interactive:
        out["kapalı"] = [s for s in svc.store.skills(uid) if s not in seen]
    return out


class ReadArgs(BaseModel):
    skill: str = Field(description="Skill adı (skill_list ya da sistem promptundaki listeden)")
    file: str | None = Field(None, description="Skill'in ek dosyası (örn. references/api.md); boşsa SKILL.md okunur")


@tool(description="Açık bir skill'in talimatlarını (SKILL.md) ya da ek dosyasını okur. Görev bir skill'in "
                  "açıklamasıyla eşleşiyorsa önce onu oku ve talimatlarını uygula.", read_only=True)
async def skill_read(ex: ToolExecution, args: ReadArgs) -> str:
    svc: SkillService = ex.agent.ctx.skills
    uid = ex.agent.session.owner_id
    if not svc.can_use(ex.agent, uid, args.skill):
        raise ValueError(f"bu oturumda açık böyle bir skill yok: {args.skill}")
    s = svc.store.get(uid, args.skill)
    ex.meta.setdefault("skills", []).append(args.skill + (f"/{args.file}" if args.file else ""))
    if args.file:
        if args.file not in s.files:
            raise ValueError(f"skill'de böyle bir dosya yok: {args.file} (var olanlar: {', '.join(sorted(s.files)) or '-'})")
        return s.files[args.file]
    extra = f"\n\n[Ek dosyalar: {', '.join(sorted(s.files))} — skill_read(skill, file) ile okunur]" if s.files else ""
    return s.body + extra


class RequestArgs(BaseModel):
    skill: str = Field(description="Kullanıcının tanımlı, bu oturumda kapalı skill'inin adı")
    reason: str = Field("", description="Kullanıcıya gösterilecek kısa gerekçe")


@tool(description="Kullanıcının bu oturumda kapalı olan bir skill'ini açması için izin ister.", read_only=True)
async def request_skill(ex: ToolExecution, args: RequestArgs) -> str:
    agent = ex.agent
    svc: SkillService = agent.ctx.skills
    if agent.parent is not None or not agent.interactive:
        raise PermissionError("bu oturum skill izni isteyemez; erişim kullanıcı tarafından önceden verilmeli "
                              "(alt ajanlar için alt ajan profilinde tanımlanır)")
    uid = agent.session.owner_id
    s = svc.store.get(uid, args.skill)
    if s is None:
        raise ValueError(f"'{args.skill}' adında bir skill tanımlı değil")
    if svc.effective(agent, uid, s.id):
        return f"'{s.id}' bu oturumda zaten açık."
    decision = await agent.ctx.approval.ask(
        agent, kind="skill", call_id=ex.call_id, title=f"Skill'i bu oturumda aç: {s.id}",
        detail={"skill": s.id, "açıklama": s.description, "gerekçe": args.reason or "-"}, choices=CHOICES)
    if decision != "allow":
        return f"Kullanıcı '{s.id}' skill'ini açmayı kabul etmedi."
    await svc.set_session(agent, s.id, True, by="onay")
    return f"'{s.id}' açıldı; skill_read ile okuyabilirsin."


class ProposeArgs(BaseModel):
    id: str = Field(description="Küçük harf, rakam, - ve _ ile kısa ad")
    description: str = Field(description="Skill'in ne zaman kullanılacağını anlatan tek cümle")
    body: str = Field(description="SKILL.md içeriği (talimatlar, markdown)")
    reason: str = Field("", description="Kullanıcıya gösterilecek gerekçe")


@tool(description="Kullanıcının skill listesine yeni bir skill eklemeyi önerir. Onay kartında tam içerik gösterilir. "
                  "Onaylanırsa kaydedilir ama KAPALI olur; kullanıcı Skill'ler sayfasından açar. Var olan skill'in "
                  "üzerine yazılmaz (var olanı değiştirmek için update_skill).", read_only=True, mutates=True)
async def propose_skill(ex: ToolExecution, args: ProposeArgs) -> str:
    agent = ex.agent
    svc: SkillService = agent.ctx.skills
    if agent.parent is not None or not agent.interactive:
        raise PermissionError("bu oturum skill ekleme önerisi yapamaz")
    uid = agent.session.owner_id
    check_id(args.id)
    desc, body = validate(args.id, args.description, args.body, {})
    if svc.store.get(uid, args.id) is not None:
        raise ValueError(f"'{args.id}' zaten tanımlı; içeriğini değiştirmek için update_skill kullan")
    decision = await agent.ctx.approval.ask(
        agent, kind="skill", call_id=ex.call_id, title=f"Skill ekle: {args.id}",
        detail={"skill": args.id, "açıklama": desc, "içerik": body, "gerekçe": args.reason or "-"}, choices=CHOICES)
    if decision != "allow":
        return f"Kullanıcı '{args.id}' skill'ini eklemeyi kabul etmedi."
    await svc.save(uid, {"id": args.id, "description": desc, "body": body, "files": {}}, new_only=True, enabled=False)
    return f"'{args.id}' kaydedildi ama kapalı. Kullanıcı Skill'ler sayfasından açınca kullanılabilir."


class UpdateArgs(BaseModel):
    skill: str = Field(description="Güncellenecek skill'in adı (skill_list ile görülür)")
    description: str | None = Field(None, description="Yeni açıklama; boşsa değişmez")
    body: str | None = Field(None, description="SKILL.md'nin YENİ TAM içeriği; boşsa değişmez")
    file: str | None = Field(None, description="Oluşturulacak/değiştirilecek ek dosya yolu (örn. references/api.md)")
    file_content: str | None = Field(None, description="`file` için yeni tam içerik")
    reason: str = Field("", description="Kullanıcıya gösterilecek gerekçe")


@tool(description="Kullanıcının var olan bir skill'ini düzenler (açıklama, SKILL.md içeriği ya da bir ek dosya). Her zaman "
                  "kullanıcı onayı ister; onay kartında fark gösterilir. Skill'in açık/kapalı durumu değişmez. "
                  "Yeni skill için propose_skill kullan.", read_only=True, mutates=True)
async def update_skill(ex: ToolExecution, args: UpdateArgs) -> str:
    agent = ex.agent
    svc: SkillService = agent.ctx.skills
    if agent.parent is not None or not agent.interactive:
        raise PermissionError("bu oturum skill düzenleyemez")
    uid = agent.session.owner_id
    old = svc.store.get(uid, args.skill)       # yalnızca sahibinin skill'i; kapalı olsa da düzenlenebilir
    if old is None:
        raise ValueError(f"'{args.skill}' adında bir skill tanımlı değil")
    if (args.file is None) != (args.file_content is None):
        raise ValueError("file ve file_content birlikte verilmeli")
    new_desc = args.description if args.description is not None else old.description
    new_body = args.body if args.body is not None else old.body
    new_files = dict(old.files)
    if args.file is not None:
        new_files[check_path(args.file)] = args.file_content
    new_desc, new_body = validate(old.id, new_desc, new_body, new_files)
    diff = changes({"description": old.description, "body": old.body}, {"description": new_desc, "body": new_body},
                   {"description": "açıklama", "body": "SKILL.md"})
    if args.file is not None and old.files.get(args.file) != args.file_content:
        diff.update(changes({args.file: old.files.get(args.file, "")}, {args.file: args.file_content}))
    if not diff:
        return f"'{old.id}' skill'inde değişiklik yok."
    decision = await agent.ctx.approval.ask(
        agent, kind="skill", call_id=ex.call_id, title=f"Skill'i güncelle: {old.id}",
        detail={"skill": old.id, **diff, "gerekçe": args.reason or "-"}, choices=CHOICES)
    if decision != "allow":
        return f"Kullanıcı '{old.id}' skill'ini güncellemeyi kabul etmedi."
    await svc.save(uid, {"id": old.id, "description": new_desc, "body": new_body, "files": new_files})
    return f"'{old.id}' güncellendi" + (" (skill açık; sonraki skill_read yeni içeriği döndürür)."
                                        if svc.effective(agent, uid, old.id) else " (skill kapalı).")


# --------------------------------------------------------------------- apply
async def apply(ctx, config: Config) -> None:
    svc = SkillService(ctx, config)
    await ctx.provide("skills", svc)
    for t in (skill_list, skill_read, request_skill, propose_skill, update_skill):
        add_tool(ctx, t)
    # profildeki araç izin listesi (`tools`) yerleşik araç adlarını sayar; skill erişimi olan ajan skill_read'i yine görür
    bypass = lambda agent: agent is not None and bool(svc.visible_skills(agent))      # noqa: E731
    skill_list.allow_bypass = skill_read.allow_bypass = bypass

    def unbypass() -> None:
        skill_list.allow_bypass = skill_read.allow_bypass = None

    ctx.effect(unbypass)

    async def on_created(agent):
        svc.load(agent)

    ctx.on("agent/created", on_created)
    for agent in list(ctx.agents.agents.values()):
        svc.load(agent)

    def section(agent) -> str | None:
        uid = agent.session.owner_id
        open_ = svc.visible_skills(agent)
        parts = []
        if open_:
            lines = [f"- {s.id}: {s.description[:LIST_DESC]}" for s in open_[:config.max_listed]]
            if len(open_) > config.max_listed:
                lines.append(f"- … ({len(open_) - config.max_listed} skill daha; skill_list ile bak)")
            parts.append("# Skill'ler (beceriler)\nKullanıcının bu oturumda açık skill'leri. Görev bir skill'in "
                         "açıklamasıyla eşleşiyorsa önce skill_read ile talimatlarını oku, sonra uygula:\n"
                         + "\n".join(lines))
        if agent.parent is None and agent.interactive:
            seen = {s.id for s in open_}
            closed = [s for s in svc.store.skills(uid) if s not in seen]
            if closed:
                parts.append("Bu oturumda KAPALI skill'ler: " + ", ".join(closed[:20])
                             + ". Gerekirse request_skill ile kullanıcıdan iste; kendiliğinden okuyamazsın.")
        return "\n\n".join(parts) or None

    ctx.effect(ctx.system_prompt.section("skills", section, order=26))

    # --------------------------------------------------------------- RPC
    gw = ctx.gateway

    async def own_root(user, session_id: str):
        s = await ctx.sessions.get(session_id)
        if s is None or s.owner_id != user["id"]:
            raise RpcError("oturum bulunamadı", "not_found", 404)
        agent = await ctx.agents.open(session_id)
        if agent is None:
            raise RpcError("oturum bulunamadı", "not_found", 404)
        return root_of(agent)

    async def s_list(user) -> dict[str, Any]:
        uid = user["id"]
        subs = ctx.get("subagents")
        names = [d["name"] for d in subs.list(uid)] if subs is not None else []
        mapped = svc.store.profiles(uid)
        return {"skills": svc.list_skills(uid), "limits": {"max": config.max_skills_per_user, "max_file_kb": MAX_FILE // 1000},
                "profiles": [{"name": n, "skills": mapped.get(n, [])} for n in names]}

    async def s_get(user, id: str) -> dict[str, Any]:
        return svc.get(user["id"], id)

    async def s_save(user, skill: dict[str, Any]) -> dict[str, Any]:
        return await svc.save(user["id"], skill)

    async def s_remove(user, id: str) -> bool:
        await svc.remove(user["id"], id)
        return True

    async def s_set_enabled(user, id: str, enabled: bool) -> bool:
        await svc.set_enabled(user["id"], id, enabled)
        return True

    async def s_put_file(user, id: str, path: str, content: str) -> bool:
        await svc.put_file(user["id"], id, path, content)
        return True

    async def s_delete_file(user, id: str, path: str) -> bool:
        await svc.delete_file(user["id"], id, path)
        return True

    async def s_import(user, data: str, id: str | None = None) -> dict[str, Any]:
        return await svc.import_zip(user["id"], data, id)

    async def s_set_profile(user, profile: str, skills: list[str]) -> bool:
        svc.set_profile(user["id"], profile, skills)
        return True

    async def s_session(user, session_id: str) -> list[dict[str, Any]]:
        return svc.session_view(await own_root(user, session_id))

    async def s_session_set(user, session_id: str, id: str, active: bool) -> bool:
        await svc.set_session(await own_root(user, session_id), id, active, by="kullanıcı")
        return True

    ctx.effect(gw.expose("skills", {
        "list": s_list, "get": s_get, "save": s_save, "remove": s_remove, "set_enabled": s_set_enabled,
        "put_file": s_put_file, "delete_file": s_delete_file, "import_zip": s_import,
        "set_profile": s_set_profile, "session": s_session, "session_set": s_session_set,
    }))
    ctx.on("skills/changed", lambda uid: gw.to_user(uid, {"t": "skills"}))
