"""Eklenti yönetimi (ctx.plugin_manager).

- Eklenti satırlarını açıp kapatır (profil dosyasına yazar, canlı uygular)
- Kurulu bundle'ları seçer
- Kurulu paketlerdeki bundle'ları listeler (paket kurulumu arayüzden yapılmaz; sunucu
  yöneticisi ``pip install`` ile kurar, sonra bundle burada etkinleştirilir)
- harness_inspect aracıyla ajana çalışan sistemin API'sini salt okunur gösterir

Korunan eklentiler (``protected: true``) buradan kapatılamaz.
"""
from __future__ import annotations

import asyncio
import importlib
import inspect
from typing import Any, Literal

from pydantic import BaseModel, Field

from harness.core.loader import installed_bundles
from harness.plugins.tools import ToolExecution, add_tool, tool

name = "plugin_manager"
inject = ("loader", "tools")


class PluginManager:
    def __init__(self, ctx) -> None:
        self.ctx = ctx
        self.loader = ctx.loader
        self._lock = asyncio.Lock()

    def plugins(self) -> list[dict[str, Any]]:
        return self.loader.describe()

    def bundles(self) -> list[dict[str, Any]]:
        selected = self.loader.profile.read()["bundles"]
        out = []
        for bname, ref in installed_bundles().items():
            out.append({"name": bname, "ref": ref, "enabled": bname in selected, "builtin": bname == "base"})
        for s in self.loader.skipped_bundles:
            out.append({"name": s["name"], "ref": None, "enabled": True, "error": s["reason"]})
        return out

    async def set_plugin_enabled(self, plugin_id: str, enabled: bool) -> dict[str, Any]:
        async with self._lock:
            row = self.loader.rows.get(plugin_id)
            if row is None:
                raise KeyError(f"eklenti yok: {plugin_id}")
            if row.protected and not enabled:
                raise PermissionError(f"'{plugin_id}' korunan bir eklenti; kapatılamaz")
            self.loader.profile.set_disabled(plugin_id, not enabled)
            changes = await self.loader.reconcile()
        await self.ctx.emit("plugins/changed")
        return changes

    async def set_bundle_enabled(self, bundle: str, enabled: bool) -> dict[str, Any]:
        if bundle == "base":
            raise PermissionError("base bundle kapatılamaz")
        async with self._lock:
            importlib.invalidate_caches()
            self.loader.profile.set_bundle(bundle, enabled)
            changes = await self.loader.reconcile()
        await self.ctx.emit("plugins/changed")
        return changes

    async def retry(self, plugin_id: str) -> None:
        await self.ctx.root.retry(plugin_id)
        await self.ctx.emit("plugins/changed")


class InspectArgs(BaseModel):
    what: Literal["services", "tools", "plugins", "events"] = Field(description="Ne listelensin")
    name: str | None = Field(None, description="Ayrıntısı istenen servis ya da araç adı")


@tool(description="Çalışan harness'ın servislerini, araçlarını, eklentilerini ve event'lerini salt okunur "
                  "listeler. Eklenti yazmadan önce gerçek API'leri öğrenmek için kullan.", read_only=True)
async def harness_inspect(ex: ToolExecution, args: InspectArgs) -> Any:
    ctx = ex.agent.ctx
    root = ctx.root
    if args.what == "plugins":
        return [{k: p[k] for k in ("id", "module", "state", "provides", "inject", "missing")} for p in ctx.loader.describe()]
    if args.what == "tools":
        if args.name:
            t = ctx.tools.get(args.name)
            return t.schema() if t else f"araç yok: {args.name}"
        return [{"name": t.name, "read_only": t.read_only, "owner": t.owner} for t in ctx.tools.list()]
    if args.what == "events":
        return sorted(name_ for name_, ls in root.events._listeners.items() if ls)
    if args.name:
        svc = root.services.get(args.name)
        if svc is None:
            return f"servis yok: {args.name}"
        methods = {}
        for mname, member in inspect.getmembers(type(svc), predicate=inspect.isfunction):
            if not mname.startswith("_"):
                methods[mname] = f"{mname}{inspect.signature(member)}"
        return {"service": args.name, "class": type(svc).__name__, "doc": (type(svc).__doc__ or "").strip(), "methods": methods}
    return sorted(root.services)


async def apply(ctx, config) -> None:
    await ctx.provide("plugin_manager", PluginManager(ctx))
    add_tool(ctx, harness_inspect)
