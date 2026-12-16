"""Çalışma dizini dışındaki yollara oturum bazında erişim (ctx.access).

Kurallar:
- Ajan varsayılan olarak sadece kullanıcının çalışma dizinine erişir. Bir ajanın izinli kökleri şunlardır: çalışma dizini,
  oturuma verilen klasörler (alt ajanlar bunları paylaşır), zamanlanmış görevde tanımlı yollar (``agent.extra_roots``) ve
  alt ajan profilinde tanımlı yollar (``agent.profile["paths"]``). Köklerin altındaki her alt klasör izinlidir; kökler
  dışındaki hiçbir yol açılamaz (dosya araçları ``resolve`` ile, ``bash`` sandbox ile bu köklere kilitlenir).
- Dışarıdaki bir yol için kullanıcıdan onay istenir: sadece bu işlem, bu oturum
  boyunca bu yol ya da (dosyaysa) bulunduğu klasör. Okuma ve yazma ayrı izinlerdir.
- İzinler oturum günlüğüne ``access/grant`` olarak yazılır; alt ajanlar ebeveynin
  izinlerini paylaşır. Kullanıcı arayüzden önceden izin verebilir ya da geri alabilir.
- Yollar sembolik bağlantılar çözüldükten sonra kontrol edilir; izin verilen
  köklerin dışına çıkılamaz.
- Harness veri dizini (config, veritabanı, diğer kullanıcıların dizinleri) ve
  /proc, /sys, /dev hiçbir koşulda açılamaz. ``workspace.grantable_roots``
  doluysa izin sadece o köklerin altında verilebilir.
"""
from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from harness.compat import IS_WINDOWS
from harness.plugins.tools import ToolExecution, add_tool, tool

name = "access"
inject = ("workspace", "approval", "sessions", "tools", "system_prompt")

SYSTEM_DIRS = [Path("/proc"), Path("/sys"), Path("/dev")]
if IS_WINDOWS:
    SYSTEM_DIRS.append(Path(os.environ.get("SystemRoot", r"C:\Windows")))


class AccessDenied(PermissionError):
    pass


def _within(p: Path, root: Path) -> bool:
    return p == root or root in p.parents


class AccessService:
    def __init__(self, ctx) -> None:
        self.ctx = ctx
        self.data_dir = ctx.data_dir.resolve()
        self.grantable = [Path(r).expanduser().resolve() for r in ctx.settings.workspace.grantable_roots]
        self._ws_cache: dict[int, Path] = {}

    # ------------------------------------------------------------- durum
    @staticmethod
    def _root_agent(agent):
        while agent.parent is not None:
            agent = agent.parent
        return agent

    def load(self, agent) -> None:
        if agent.parent is not None:
            agent.grants = agent.parent.grants
            return
        grants: list[dict[str, Any]] = []
        for ev in agent.session.events:
            if ev["type"] == "access/grant":
                self._merge(grants, ev["data"]["path"], ev["data"]["write"])
            elif ev["type"] == "access/revoke":
                grants[:] = [g for g in grants if g["path"] != ev["data"]["path"]]
        agent.grants = grants

    @staticmethod
    def _merge(grants: list[dict[str, Any]], path: str, write: bool) -> None:
        for g in grants:
            if g["path"] == path:
                g["write"] = g["write"] or write
                return
        grants.append({"path": path, "write": write})

    def _standing(self, agent, entries) -> list[tuple[Path, bool]]:
        """Kalıcı tanımlardaki (profil/zamanlanmış görev) yollar; ortadan kalkmış ya da artık izin verilemeyenler elenir."""
        out = []
        for e in entries or []:
            p = Path(e["path"]).resolve()
            if p.exists() and not self.grant_error(agent, p):
                out.append((p, bool(e.get("write"))))
        return out

    def roots(self, agent) -> list[tuple[Path, bool]]:
        out = [(agent.workspace, True)]
        out += [(Path(g["path"]), g["write"]) for g in agent.grants]
        out += self._standing(agent, getattr(self._root_agent(agent), "extra_roots", None))
        out += self._standing(agent, (getattr(agent, "profile", None) or {}).get("paths"))
        return out

    # ------------------------------------------------------------- kontroller
    def normalize(self, agent, raw: str) -> Path:
        p = Path(raw).expanduser()
        if not p.is_absolute():
            p = agent.workspace / p
        return p.resolve()

    def protected_reason(self, agent, p: Path) -> str | None:
        return self._protected(agent.session.owner_id, p)

    def _ws(self, uid: int) -> Path:
        ws = self._ws_cache.get(uid)
        if ws is None:
            ws = self._ws_cache[uid] = self.ctx.workspace.for_user(uid).resolve()
        return ws

    def _protected(self, uid: int, p: Path) -> str | None:
        ws = self._ws(uid)
        if _within(p, self.data_dir) and not _within(p, ws):
            return "harness veri dizini korunuyor"
        for sd in SYSTEM_DIRS:
            if _within(p, sd):
                return f"{sd} sistem dizinine erişilemez"
        return None

    def grant_error(self, agent, p: Path) -> str | None:
        return self._grant_error(agent.session.owner_id, p)

    def _grant_error(self, uid: int, p: Path) -> str | None:
        if p.parent == p:                              # "/" (Windows'ta sürücü kökü, ör. C:\)
            return "kök dizine (/) izin verilemez"
        reason = self._protected(uid, p)
        if reason:
            return reason
        if _within(self.data_dir, p):
            return "bu dizin harness veri dizinini kapsıyor; daha alt bir klasör seçin"
        if self.grantable and not any(_within(p, r) for r in self.grantable):
            return "bu yol izin verilebilir köklerin dışında (workspace.grantable_roots)"
        return None

    def allowed(self, agent, p: Path, write: bool) -> bool:
        if self.protected_reason(agent, p):
            return False
        for root, can_write in self.roots(agent):
            if _within(p, root.resolve()) and (can_write or not write):
                return True
        return False

    # ------------------------------------------------------------- kalıcı yol tanımları
    def validate_paths(self, uid: int, entries: Any) -> list[dict[str, Any]]:
        """Zamanlanmış görev / alt ajan profili için yol listesini doğrular ve normalleştirir.

        Girdi: ``[{"path": ..., "write": bool}]`` (ya da düz yol metinleri = okuma). Göreli yollar kullanıcının çalışma
        dizinine göredir. Yol var olmalı ve oturum izniyle aynı kurallardan geçmeli (kök dizin, harness veri dizini,
        ``grantable_roots`` dışı yollar reddedilir). Aynı yol iki kez verilirse yazma olan kazanır.
        """
        if entries is None:
            return []
        if not isinstance(entries, list):
            raise ValueError("yollar bir liste olmalı")
        ws = self.ctx.workspace.for_user(uid)
        merged: dict[str, bool] = {}
        for e in entries:
            raw = str(e.get("path", "") if isinstance(e, dict) else e).strip()
            write = bool(e.get("write")) if isinstance(e, dict) else False
            if not raw:
                continue
            p = Path(raw).expanduser()
            p = (p if p.is_absolute() else ws / p).resolve()
            err = self._grant_error(uid, p)
            if err:
                raise ValueError(f"{raw}: {err}")
            if not p.exists():
                raise ValueError(f"{raw}: yol bulunamadı")
            merged[str(p)] = merged.get(str(p), False) or write
        return [{"path": k, "write": v} for k, v in merged.items()]

    # ------------------------------------------------------------- izin verme
    async def grant(self, agent, raw_path: str, write: bool, *, by: str) -> dict[str, Any]:
        p = self.normalize(agent, raw_path)
        err = self.grant_error(agent, p)
        if err:
            raise AccessDenied(err)
        if not p.exists():
            raise AccessDenied(f"yol bulunamadı: {p}")
        self._merge(agent.grants, str(p), write)
        root = self._root_agent(agent)
        await self.ctx.sessions.append(root.session, "access/grant", {"path": str(p), "write": write, "by": by})
        await self.ctx.emit("access/changed", root)
        return {"path": str(p), "write": write}

    async def revoke(self, agent, raw_path: str) -> None:
        root = self._root_agent(agent)
        agent.grants[:] = [g for g in agent.grants if g["path"] != raw_path]
        await self.ctx.sessions.append(root.session, "access/revoke", {"path": raw_path})
        await self.ctx.emit("access/changed", root)

    async def resolve(self, ex: ToolExecution, raw: str, *, write: bool) -> Path:
        """Aracın kullanacağı yolu döndürür; gerekirse kullanıcıdan izin ister."""
        agent = ex.agent
        p = self.normalize(agent, raw or ".")
        reason = self.protected_reason(agent, p)
        if reason:
            raise AccessDenied(f"{p}: {reason}")
        if self.allowed(agent, p, write):
            return p
        once = ex.meta.setdefault("access_once", set())
        if (str(p), write) in once or (str(p), True) in once:
            return p
        kind = "yazma" if write else "okuma"
        if _within(self.data_dir, p):
            raise AccessDenied(f"{p}: bu dizin harness veri dizinini kapsıyor; daha alt bir klasör kullanın")
        if not agent.interactive:
            raise AccessDenied(
                f"{p} bu oturum için tanımlı klasörlerin dışında ({kind} izni yok). Bu etkileşimsiz oturum (zamanlanmış görev, "
                f"API, onların alt ajanları) izin isteyemez; klasör Zamanlanmış görevler sayfasında görevin ya da Alt "
                f"ajanlar sayfasında profilin \"{'Yazabileceği' if write else 'Okuyabileceği'} klasörler\" listesine "
                f"eklenmeli. Erişebildiğin yerler: {self.describe_roots(agent)}")
        err = self.grant_error(agent, p)
        if err:
            raise AccessDenied(f"{p}: {err}")
        choices = [{"id": "once", "label": "Sadece bu işlem", "primary": True},
                   {"id": "path", "label": f"Oturum boyunca: {p.name or p}"}]
        parent = p.parent
        if (not p.is_dir()) and parent != p and not self.grant_error(agent, parent):
            choices.append({"id": "parent", "label": f"Oturum boyunca klasör: {parent}"})
        choices.append({"id": "deny", "label": "Reddet", "danger": True})
        started = time.time()
        decision = await self.ctx.approval.ask(
            agent, kind="access", call_id=ex.call_id,
            title=f"Çalışma dizini dışına {kind} erişimi",
            detail={"yol": str(p), "erişim": kind, "araç": ex.name}, choices=choices)
        waited = round(time.time() - started, 1)
        log = ex.meta.setdefault("access", [])
        if decision == "once":
            once.add((str(p), write))
            log.append(f"{p} ({kind}): sadece bu işlem ({waited} sn)")
            return p
        if decision in ("path", "parent"):
            target = p if decision == "path" else parent
            await self.grant(agent, str(target), write, by="onay")
            log.append(f"{target} ({kind}): oturum boyunca ({waited} sn)")
            return p
        log.append(f"{p} ({kind}): reddedildi")
        raise AccessDenied(f"kullanıcı {p} için {kind} iznini {'reddetti' if decision == 'deny' else 'yanıtlamadı'}")

    def describe_roots(self, agent) -> str:
        return "; ".join(f"{p} ({'okuma+yazma' if w else 'sadece okuma'})" for p, w in self.roots(agent))

    def display(self, agent, p: Path) -> str:
        try:
            return str(p.relative_to(agent.workspace))
        except ValueError:
            return str(p)


class RequestArgs(BaseModel):
    path: str = Field(description="Erişilmek istenen mutlak klasör ya da dosya yolu")
    write: bool = Field(False, description="Yazma izni de gerekiyorsa true")
    reason: str = Field("", description="Kullanıcıya gösterilecek kısa gerekçe")


@tool(description="Çalışma dizini dışındaki bir klasör ya da dosya için kullanıcıdan oturum boyunca erişim izni "
                  "ister. Kullanıcının başka bir yerdeki kodu üzerinde çalışmadan önce kullan.", read_only=True)
async def request_access(ex: ToolExecution, args: RequestArgs) -> str:
    svc = ex.agent.ctx.access
    agent = ex.agent
    p = svc.normalize(agent, args.path)
    kind = "yazma" if args.write else "okuma"
    if svc.allowed(agent, p, args.write):
        return f"{p} için {kind} izni zaten var."
    if not agent.interactive:
        raise AccessDenied("etkileşimsiz oturum izin isteyemez")
    err = svc.grant_error(agent, p)
    if err:
        raise AccessDenied(f"{p}: {err}")
    if not p.exists():
        raise AccessDenied(f"yol bulunamadı: {p}")
    decision = await ex.agent.ctx.approval.ask(
        agent, kind="access", call_id=ex.call_id, title=f"Oturum boyunca {kind} erişimi",
        detail={"yol": str(p), "erişim": kind, "gerekçe": args.reason or "-"},
        choices=[{"id": "allow", "label": "İzin ver", "primary": True},
                 {"id": "deny", "label": "Reddet", "danger": True}])
    if decision != "allow":
        ex.meta.setdefault("access", []).append(f"{p} ({kind}): reddedildi")
        return f"Kullanıcı {p} için {kind} iznini vermedi."
    await svc.grant(agent, str(p), args.write, by="onay")
    ex.meta.setdefault("access", []).append(f"{p} ({kind}): oturum boyunca")
    return f"{p} için bu oturum boyunca {kind} izni verildi."


async def apply(ctx, config) -> None:
    svc = AccessService(ctx)
    await ctx.provide("access", svc)
    add_tool(ctx, request_access)

    async def on_created(agent):
        svc.load(agent)

    ctx.on("agent/created", on_created)
    for agent in ctx.get("agents").agents.values() if ctx.get("agents") else []:
        svc.load(agent)

    def section(agent) -> str | None:
        rows = [(str(p), w) for p, w in svc.roots(agent)[1:]]       # ilki çalışma dizini (ortam bölümünde)
        if not rows:
            return None
        lines = [f"- {p} ({'okuma+yazma' if w else 'sadece okuma'})" for p, w in rows]
        return ("# Ek erişim izinleri\nÇalışma dizinine ek olarak şu yollara (ve altındaki her şeye) erişimin var; "
                "araçlarda mutlak yol olarak kullanabilirsin. Bunların ve çalışma dizininin dışındaki hiçbir yola "
                "erişemezsin (bash dahil):\n" + "\n".join(lines))

    ctx.effect(ctx.system_prompt.section("access", section, order=15))
