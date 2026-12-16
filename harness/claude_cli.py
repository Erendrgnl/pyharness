"""``python -m harness claude``: çalışan harness sunucusundaki Claude Code sağlayıcısına istek atar.

Sunucunun ``/v1/runs`` uç noktasını (SSE) kullanır; bu yüzden sunucu tarafındaki izin, oturum ve izleme kayıtları
web arayüzündeki sohbetlerle aynıdır (oturum "api" kaynaklı olarak listede görünür).
Çıkış kodu: 0 başarılı, 1 hata/iptal, 2 kullanım hatası, 3 bağlantı/yetki hatası.
"""
from __future__ import annotations

import json
import os
import sys
from typing import Any

import httpx

from harness.i18n import _

DIM, RESET = "\033[2m", "\033[0m"


def _prompt(args) -> str:
    text = " ".join(args.prompt).strip()
    if text in ("", "-"):
        if sys.stdin.isatty():
            sys.exit(_("istek metni verilmedi (argüman ya da stdin)"))
        text = sys.stdin.read().strip()
    elif args.stdin:
        piped = sys.stdin.read().strip()      # `git diff | harness claude --stdin "bunu incele"`
        if piped:
            text = f"{text}\n\n{piped}"
    if not text:
        sys.exit(_("istek metni boş"))
    return text


def _sse(resp: httpx.Response):
    event = "message"
    for line in resp.iter_lines():
        if line.startswith("event:"):
            event = line[6:].strip()
        elif line.startswith("data:"):
            try:
                yield event, json.loads(line[5:].strip())
            except json.JSONDecodeError:
                continue
        elif line == "":
            event = "message"


def run_claude(args) -> int:
    key = args.key or os.environ.get("HARNESS_API_KEY")
    if not key:
        print(_("API anahtarı yok: --key ya da $HARNESS_API_KEY (üretmek için: python -m harness apikey new NAME --user KULLANICI)"),
              file=sys.stderr)
        return 2
    body: dict[str, Any] = {"prompt": _prompt(args), "model": args.model, "timeout": args.timeout,
                            "stream": not args.json, "wait": True}
    for field in ("mode", "effort"):
        if getattr(args, field):
            body[field] = getattr(args, field)
    if args.session:
        body["session_id"] = args.session
    base = args.url.rstrip("/")
    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
    timeout = httpx.Timeout(args.timeout + 30, connect=10)
    try:
        with httpx.Client(timeout=timeout, headers=headers, trust_env=False) as client:
            if args.json:
                r = client.post(f"{base}/v1/runs", json=body)
                _check(r)
                print(json.dumps(r.json(), ensure_ascii=False, indent=2))
                return 0 if r.json().get("status") == "stop" else 1
            with client.stream("POST", f"{base}/v1/runs", json=body) as resp:
                if resp.status_code >= 400:
                    resp.read()
                    _check(resp)
                return _consume(resp, args.quiet)
    except httpx.ConnectError:
        print(_("harness sunucusuna bağlanılamadı: {0}", base), file=sys.stderr)
        return 3
    except KeyboardInterrupt:
        print(_("\nbölündü (sunucudaki tur sürebilir; durdurmak için POST /v1/sessions/<id>/cancel)"), file=sys.stderr)
        return 1
    except _HttpFailure as exc:
        print(exc, file=sys.stderr)
        return 3


class _HttpFailure(Exception):
    pass


def _check(r: httpx.Response) -> None:
    if r.status_code < 400:
        return
    try:
        msg = r.json()["error"]["message"]
    except (ValueError, KeyError, TypeError):
        msg = r.text[:300]
    raise _HttpFailure(f"HTTP {r.status_code}: {msg}")


def _consume(resp: httpx.Response, quiet: bool) -> int:
    session_id, status, error, wrote, in_note = None, "stop", None, False, False
    tty = sys.stderr.isatty()
    for event, data in _sse(resp):
        if event == "session":
            session_id = data.get("session_id")
        elif event == "delta":
            kind, text = data.get("type"), data.get("text", "")
            if kind == "text":
                if in_note and not quiet:
                    sys.stderr.write(RESET if tty else "")
                    in_note = False
                sys.stdout.write(text)
                sys.stdout.flush()
                wrote = True
            elif kind == "reasoning" and not quiet:
                sys.stderr.write((DIM if tty and not in_note else "") + text)
                sys.stderr.flush()
                in_note = True
        elif event == "end":
            status, error = data.get("status", "stop"), data.get("error")
    if in_note and tty:
        sys.stderr.write(RESET)
    if wrote:
        sys.stdout.write("\n")
    if error:
        print(f"hata: {error}", file=sys.stderr)
    if session_id:
        print(f"oturum: {session_id}", file=sys.stderr)
    return 0 if status == "stop" and not error else 1
