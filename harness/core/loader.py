"""Bundle ve profil katmanlarını birleştirip eklenti ağacını kurar.

Katman sırası (sonraki kazanır):
    1. profildeki ``bundles`` listesi, sırayla (``base`` her zaman ilk)
    2. profilin kendi ``overrides`` listesi
    3. ``--patch`` dosyaları (komut satırı)

Bir bundle dosyası bir işlem listesidir::

    - insert:
        - id: shell
          plugin: harness.plugins.shell
          config: {timeout: 120}
    - id: shell            # var olan satırı değiştir
      config: {timeout: 60}
      config_mode: merge   # merge (varsayılan) | replace
    - id: terminal
      disabled: true
"""
from __future__ import annotations

import copy
import importlib
import importlib.metadata
import importlib.resources
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from .context import PluginRuntime, Root, State

log = logging.getLogger("harness.loader")

BUILTIN_BUNDLES = {
    "base": "harness.bundles:base.yaml",
}
ENTRY_POINT_GROUP = "harness.bundles"


@dataclass
class Row:
    id: str
    plugin: str
    config: dict[str, Any] = field(default_factory=dict)
    disabled: bool = False
    protected: bool = False
    source: str = ""
    description: str = ""

    def signature(self) -> tuple:
        return (self.plugin, yaml.safe_dump(self.config, sort_keys=True), self.disabled)


def _read_resource(ref: str) -> list[Any]:
    pkg, _, filename = ref.partition(":")
    text = importlib.resources.files(pkg).joinpath(filename).read_text(encoding="utf-8")
    return yaml.safe_load(text) or []


def installed_bundles() -> dict[str, str]:
    """``harness.bundles`` entry point'i olan pip paketleri: ad → 'paket:bundle.yaml'."""
    found = dict(BUILTIN_BUNDLES)
    for ep in importlib.metadata.entry_points(group=ENTRY_POINT_GROUP):
        value = ep.value if ":" in ep.value else f"{ep.value}:bundle.yaml"
        found[ep.name] = value
    return found


def apply_patch(rows: dict[str, Row], ops: list[Any], source: str) -> None:
    for op in ops or []:
        if not isinstance(op, dict):
            raise ValueError(f"{source}: geçersiz patch öğesi: {op!r}")
        if "insert" in op:
            for item in op["insert"] or []:
                if "id" not in item or "plugin" not in item:
                    raise ValueError(f"{source}: insert satırında id ve plugin zorunlu: {item!r}")
                rows[item["id"]] = Row(
                    id=item["id"],
                    plugin=item["plugin"],
                    config=copy.deepcopy(item.get("config") or {}),
                    disabled=bool(item.get("disabled", False)),
                    protected=bool(item.get("protected", False)),
                    source=source,
                    description=item.get("description", ""),
                )
            continue
        rid = op.get("id")
        if rid not in rows:
            log.warning("%s: '%s' satırı bulunamadı, patch atlandı", source, rid)
            continue
        row = rows[rid]
        if "plugin" in op:
            row.plugin = op["plugin"]
        if "config" in op:
            if op.get("config_mode", "merge") == "replace":
                row.config = copy.deepcopy(op["config"] or {})
            else:
                merged = copy.deepcopy(row.config)
                merged.update(op["config"] or {})
                row.config = merged
        if "disabled" in op:
            row.disabled = bool(op["disabled"])
        row.source = f"{row.source} → {source}"


class Profile:
    """``data_dir/profile.yaml`` dosyasının okunup yazılması."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def read(self) -> dict[str, Any]:
        if not self.path.exists():
            return {"bundles": ["base"], "overrides": []}
        data = yaml.safe_load(self.path.read_text(encoding="utf-8")) or {}
        data.setdefault("bundles", ["base"])
        data.setdefault("overrides", [])
        if "base" not in data["bundles"]:
            data["bundles"].insert(0, "base")
        return data

    def write(self, data: dict[str, Any]) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")
        tmp.replace(self.path)

    def set_disabled(self, plugin_id: str, disabled: bool) -> None:
        data = self.read()
        ov = [o for o in data["overrides"] if not (o.get("id") == plugin_id and set(o) <= {"id", "disabled"})]
        ov.append({"id": plugin_id, "disabled": disabled})
        data["overrides"] = ov
        self.write(data)

    def set_bundle(self, name: str, enabled: bool) -> None:
        data = self.read()
        bundles = [b for b in data["bundles"] if b != name]
        if enabled:
            bundles.append(name)
        data["bundles"] = bundles
        self.write(data)


class Loader:
    def __init__(self, root: Root, profile: Profile, extra_patches: list[Path] | None = None) -> None:
        self.root = root
        self.profile = profile
        self.extra_patches = extra_patches or []
        self.rows: dict[str, Row] = {}
        self._applied: dict[str, tuple] = {}
        self.skipped_bundles: list[dict[str, str]] = []

    def compose(self) -> dict[str, Row]:
        rows: dict[str, Row] = {}
        data = self.profile.read()
        available = installed_bundles()
        self.skipped_bundles = []
        for name in data["bundles"]:
            ref = available.get(name)
            if ref is None:
                self.skipped_bundles.append({"name": name, "reason": "kurulu değil"})
                continue
            try:
                apply_patch(rows, _read_resource(ref), f"bundle:{name}")
            except Exception as exc:
                log.exception("bundle okunamadı: %s", name)
                self.skipped_bundles.append({"name": name, "reason": str(exc)})
        apply_patch(rows, data["overrides"], "profil")
        for p in self.extra_patches:
            apply_patch(rows, yaml.safe_load(p.read_text(encoding="utf-8")) or [], f"patch:{p.name}")
        return rows

    def _build_runtime(self, row: Row) -> PluginRuntime:
        module = importlib.import_module(row.plugin)
        config: Any = row.config
        model = getattr(module, "Config", None)
        if model is not None:
            config = model.model_validate(row.config or {})
        return PluginRuntime(id=row.id, module_name=row.plugin, module=module, config=config, protected=row.protected)

    async def reconcile(self) -> dict[str, list[str]]:
        """İstenen ağaçla çalışan ağacı karşılaştırır; sadece değişen satırları dokunur."""
        desired = self.compose()
        changes: dict[str, list[str]] = {"stopped": [], "started": [], "restarted": [], "failed": []}
        async with self.root.lock.hold():
            # 1) kaldırılan veya kapatılanları ters sırada durdur
            for pid in reversed(list(self._applied)):
                row = desired.get(pid)
                if row is None or row.disabled:
                    await self.root.unmount(pid)
                    self._applied.pop(pid, None)
                    changes["stopped"].append(pid)
            # 2) yeni ve değişenleri bağla
            for pid, row in desired.items():
                if row.disabled:
                    continue
                prev = self._applied.get(pid)
                if prev == row.signature():
                    continue
                if prev is not None:
                    await self.root.unmount(pid)
                    changes["restarted"].append(pid)
                else:
                    changes["started"].append(pid)
                try:
                    runtime = self._build_runtime(row)
                except Exception as exc:
                    log.exception("eklenti yüklenemedi: %s", pid)
                    changes["failed"].append(pid)
                    failed = PluginRuntime(id=pid, module_name=row.plugin, module=None, config=row.config, protected=row.protected)
                    failed.state, failed.error = State.FAILED, f"{type(exc).__name__}: {exc}"
                    self.root.plugins[pid] = failed
                    self._applied[pid] = row.signature()
                    continue
                await self.root.mount(runtime)
                self._applied[pid] = row.signature()
        self.rows = desired
        return changes

    def describe(self) -> list[dict[str, Any]]:
        out = []
        for pid, row in self.rows.items():
            rt = self.root.plugins.get(pid)
            info = rt.describe() if rt and rt.module is not None else {
                "id": pid, "module": row.plugin, "state": "failed" if rt else "disabled",
                "error": rt.error if rt else None, "missing": [], "provides": [], "inject": [],
            }
            if row.disabled:
                info["state"] = "disabled"
            info.update({
                "source": row.source,
                "disabled": row.disabled,
                "protected": row.protected,
                "description": row.description or info.get("description", ""),
            })
            out.append(info)
        return out
