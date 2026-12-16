"""Uygulamanın kurulması ve çalıştırılması."""
from __future__ import annotations

import asyncio
import logging
import os
import signal
import sys
from pathlib import Path

from harness.core.context import Root
from harness.core.loader import Loader, Profile
from harness.http import HttpHost
from harness.i18n import LANG, _
from harness.settings import DEFAULT_CONFIG, DEFAULT_CONFIG_EN, Settings

log = logging.getLogger("harness")

REQUIRED = ("db", "auth", "sessions", "llm", "tools", "agents", "approval", "gateway", "web_ui")


def init_data_dir(data_dir: Path) -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(data_dir, 0o700)
    cfg = data_dir / "config.yaml"
    if not cfg.exists():
        cfg.write_text(DEFAULT_CONFIG if LANG == "tr" else DEFAULT_CONFIG_EN, encoding="utf-8")
    prof = data_dir / "profile.yaml"
    if not prof.exists():
        prof.write_text(("# Seçili bundle'lar ve satır değişiklikleri" if LANG == "tr" else "# Selected bundles and row overrides") + "\nbundles: [base]\noverrides: []\n", encoding="utf-8")


async def build(data_dir: Path, *, patches: list[Path] | None = None, extra_services: dict | None = None) -> tuple[Root, Loader]:
    init_data_dir(data_dir)
    settings = Settings.load(data_dir / "config.yaml")
    root = Root(settings, data_dir)
    http = HttpHost(settings.server.trusted_hosts)
    await root.register_service("http", http, None)
    for key, svc in (extra_services or {}).items():
        await root.register_service(key, svc, None)
    loader = Loader(root, Profile(data_dir / "profile.yaml"), patches)
    await root.register_service("loader", loader, None)
    await loader.reconcile()
    for b in loader.skipped_bundles:
        log.warning(_("bundle atlandı: %s (%s)"), b["name"], b["reason"])
    for p in root.pending_report():
        log.warning("eklenti bekliyor: %s, eksik servisler: %s", p["id"], ", ".join(p["missing"]))
    failed = [pid for pid in REQUIRED if pid in root.plugins and root.plugins[pid].state.value != "running"]
    if failed:
        details = "; ".join(f"{pid}: {root.plugins[pid].error or root.plugins[pid].missing}" for pid in failed)
        await root.dispose()
        raise SystemExit(_("zorunlu eklentiler başlatılamadı: {0}", details))
    return root, loader


async def serve(data_dir: Path, patches: list[Path] | None = None) -> None:
    import uvicorn

    restart_flag = {"value": False}
    stop = asyncio.Event()

    def request_restart() -> None:
        restart_flag["value"] = True
        stop.set()

    root, _loader = await build(data_dir, patches=patches, extra_services={"restart": request_restart})
    settings: Settings = root.settings
    http = root.services["http"]
    config = uvicorn.Config(http.app, host=settings.server.host, port=settings.server.port,
                            log_level="info", proxy_headers=False, ws_ping_interval=20)
    server = uvicorn.Server(config)
    server.install_signal_handlers = lambda: None  # sinyalleri biz yönetiyoruz

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)

    serve_task = asyncio.create_task(server.serve())
    log.info("PyHarness http://%s:%s adresinde", settings.server.host, settings.server.port)
    waiter = asyncio.create_task(stop.wait())
    await asyncio.wait({serve_task, waiter}, return_when=asyncio.FIRST_COMPLETED)
    server.should_exit = True
    await asyncio.wait({serve_task}, timeout=10)
    await root.dispose()
    if restart_flag["value"]:
        log.info(_("yeniden başlatılıyor"))
        os.execv(sys.executable, [sys.executable, "-m", "harness", *sys.argv[1:]])
