"""Komut satırı.

    python -m harness init      --data ./data         # veri dizini + ilk yönetici
    python -m harness serve     --data ./data         # sunucuyu başlat
    python -m harness user add  --data ./data NAME [--admin]
    python -m harness user passwd --data ./data NAME
    python -m harness plugins   --data ./data         # eklenti ağacını göster
    python -m harness apikey new NAME --user KULLANICI [--mode read-only|ask|auto]
    python -m harness claude "istek" [--model claudecode/sonnet] [--mode ...]   # çalışan sunucudaki Claude Code'a istek at
"""
from __future__ import annotations

import argparse
import asyncio
import getpass
import logging
import os
import sys
from pathlib import Path

from harness.app import build, init_data_dir, serve
from harness.i18n import _


def _data_dir(args) -> Path:
    return Path(args.data or os.environ.get("HARNESS_DATA", "./data")).resolve()


def _password(prompt: str = "Parola: ") -> str:
    env = os.environ.get("HARNESS_ADMIN_PASSWORD")
    if env:
        return env
    p1 = getpass.getpass(_(prompt))
    p2 = getpass.getpass(_("Parola (tekrar): "))
    if p1 != p2:
        sys.exit(_("parolalar eşleşmiyor"))
    return p1


async def _with_auth(data_dir: Path, fn):
    root, _ = await build(data_dir)
    try:
        return await fn(root.services["auth"])
    finally:
        await root.dispose()


def main(argv: list[str] | None = None) -> None:
    # --data ve -v hem alt komuttan önce hem sonra yazılabilsin
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--data", default=argparse.SUPPRESS, help=_("veri dizini (varsayılan ./data ya da $HARNESS_DATA)"))
    common.add_argument("-v", "--verbose", action="store_true", default=argparse.SUPPRESS)

    parser = argparse.ArgumentParser(
        prog="harness", parents=[common], description=_("PyHarness - eklenti tabanlı ajan sunucusu"),
        epilog=_("Örnek: python -m harness --data ~/.pyharness init  |  python -m harness --data ~/.pyharness serve"),
    )
    sub = parser.add_subparsers(dest="cmd", metavar="KOMUT")

    sub.add_parser("init", parents=[common], help=_("veri dizinini ve ilk yöneticiyi oluştur"))
    sp = sub.add_parser("serve", parents=[common], help=_("sunucuyu başlat"))
    sp.add_argument("--patch", action="append", default=[], help=_("ek patch YAML dosyası"))
    up = sub.add_parser("user", parents=[common], help=_("kullanıcı işlemleri (add, passwd)"))
    usub = up.add_subparsers(dest="ucmd", metavar=_("İŞLEM"), required=True)
    ua = usub.add_parser("add", parents=[common], help=_("kullanıcı ekle"))
    ua.add_argument("name")
    ua.add_argument("--admin", action="store_true", help=_("yönetici rolüyle"))
    upw = usub.add_parser("passwd", parents=[common], help=_("parola değiştir"))
    upw.add_argument("name")
    sub.add_parser("plugins", parents=[common], help=_("eklenti ağacını göster"))
    kp = sub.add_parser("apikey", parents=[common], help=_("dış API anahtarı üret (config.yaml için)"))
    ksub = kp.add_subparsers(dest="kcmd", metavar=_("İŞLEM"), required=True)
    kn = ksub.add_parser("new", parents=[common], help=_("yeni anahtar üret"))
    kn.add_argument("name", help=_("anahtarın adı, örn. ci-pipeline"))
    kn.add_argument("--user", required=True, help=_("anahtarın adına çalışacağı harness kullanıcı adı"))
    kn.add_argument("--mode", default="read-only", choices=["read-only", "ask", "auto"], help=_("en geniş izin modu"))

    cp = sub.add_parser("claude", parents=[common], help=_("çalışan harness sunucusu üzerinden Claude Code'a istek at (/v1/runs)"),
                        description=_("Prompt argümanlardan ya da stdin'den okunur. Sunucu adresi $HARNESS_URL, anahtar $HARNESS_API_KEY."))
    cp.add_argument("prompt", nargs="*", help=_("istek metni; boşsa (ya da '-') stdin okunur"))
    cp.add_argument("--url", default=os.environ.get("HARNESS_URL", "http://127.0.0.1:8700"), help=_("harness adresi"))
    cp.add_argument("--key", default=None, help=_("API anahtarı (varsayılan $HARNESS_API_KEY; komut satırında görünmesin diye ortam değişkeni önerilir)"))
    cp.add_argument("--model", default=os.environ.get("HARNESS_CLAUDE_MODEL", "claudecode/sonnet"), help=_("model: claudecode/<opus|sonnet|haiku|default>"))
    cp.add_argument("--mode", choices=["read-only", "ask", "auto"], default=None, help=_("izin modu (anahtarın modunu aşamaz)"))
    cp.add_argument("--effort", choices=["low", "medium", "high", "xhigh", "max"], default=None, help=_("akıl yürütme düzeyi"))
    cp.add_argument("--session", default=None, help=_("mevcut harness oturum kimliği; konuşmaya devam eder"))
    cp.add_argument("--timeout", type=float, default=900, help=_("saniye (varsayılan 900)"))
    cp.add_argument("--stdin", action="store_true", help=_("prompt argümanı verilmişse stdin içeriğini de sonuna ekle"))
    cp.add_argument("--quiet", action="store_true", help=_("araç/düşünce satırlarını stderr'e yazma"))
    cp.add_argument("--json", action="store_true", help=_("akış yerine tek JSON sonuç yaz"))

    args = parser.parse_args(argv)
    if args.cmd is None:
        parser.print_help()
        sys.exit(2)
    args.data = getattr(args, "data", None)
    args.verbose = getattr(args, "verbose", False)
    quiet = logging.INFO if args.cmd == "serve" else logging.WARNING
    logging.basicConfig(level=logging.DEBUG if args.verbose else quiet,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    data_dir = _data_dir(args)

    if args.cmd == "init":
        init_data_dir(data_dir)
        print(_("Veri dizini: {0}", data_dir))
        print(_("Ayarlar: {0} (model servisi adresini ve API anahtarını buraya yazın)", data_dir / "config.yaml"))

        async def go(auth):
            if await auth.count_users() > 0:
                print(_("Kullanıcılar zaten var; yönetici oluşturulmadı."))
                return
            name_ = os.environ.get("HARNESS_ADMIN_USER") or input(_("Yönetici kullanıcı adı [admin]: ")).strip() or "admin"
            user = await auth.create_user(name_, _password(), "admin")
            print(_("Yönetici oluşturuldu: {0}", user["username"]))

        asyncio.run(_with_auth(data_dir, go))
    elif args.cmd == "serve":
        asyncio.run(serve(data_dir, [Path(p) for p in args.patch]))
    elif args.cmd == "user":
        async def go(auth):
            if args.ucmd == "add":
                user = await auth.create_user(args.name, _password(), "admin" if args.admin else "user")
                print(_("Oluşturuldu: {0} ({1})", user["username"], user["role"]))
            else:
                row = await auth.db.fetchone("SELECT id FROM users WHERE username=?", (args.name,))
                if row is None:
                    sys.exit(_("kullanıcı yok"))
                await auth.update_user(row["id"], password=_password("Yeni parola: "))
                print(_("Parola güncellendi"))

        asyncio.run(_with_auth(data_dir, go))
    elif args.cmd == "claude":
        from harness.claude_cli import run_claude
        sys.exit(run_claude(args))
    elif args.cmd == "apikey":
        from harness.plugins.auth import new_api_key
        raw, digest = new_api_key()
        print(_("Anahtar (sadece şimdi gösteriliyor; dış sisteme bunu verin):\n"))
        print(f"    {raw}\n")
        print(_("{0} içindeki api_keys listesine ekleyin:\n", data_dir / "config.yaml"))
        print(f"  - name: {args.name}\n    user: {args.user}\n    mode: {args.mode}\n    key_sha256: {digest}\n")
        print(_("Değişiklik yeniden başlatmadan geçerli olur. Kullanım: Authorization: Bearer <anahtar>"))
    elif args.cmd == "plugins":
        async def show():
            root, loader = await build(data_dir)
            try:
                for p in loader.describe():
                    miss = f" eksik: {', '.join(p['missing'])}" if p["missing"] else ""
                    err = f" hata: {p['error']}" if p.get("error") else ""
                    print(f"{p['id']:<16} {p['state']:<9} {p['module']}{miss}{err}")
            finally:
                await root.dispose()

        asyncio.run(show())


if __name__ == "__main__":
    main()
