"""Sandbox testleri için stdio MCP sunucusu: dosya okur/yazar, çalışma ortamını ve ağı yoklar."""
from __future__ import annotations

import json
import os
import socket
import sys

OBJ = {"type": "object", "properties": {}}
TOOLS = [
    {"name": "read", "description": "Dosya okur.", "inputSchema": {"type": "object", "properties": {"path": {"type": "string"}}}},
    {"name": "write", "description": "Dosya yazar.", "inputSchema": {"type": "object", "properties": {"path": {"type": "string"}, "text": {"type": "string"}}}},
    {"name": "where", "description": "cwd ve HOME.", "inputSchema": OBJ},
    {"name": "net", "description": "Yerel porta bağlanır.", "inputSchema": {"type": "object", "properties": {"port": {"type": "integer"}}}},
]


def send(msg: dict) -> None:
    sys.stdout.write(json.dumps(msg) + "\n")
    sys.stdout.flush()


def call(name: str, a: dict) -> str:
    try:
        if name == "read":
            return open(a["path"], encoding="utf-8").read()
        if name == "write":
            open(a["path"], "w", encoding="utf-8").write(a.get("text", ""))
            return "yazildi"
        if name == "where":
            return json.dumps({"cwd": os.path.realpath(os.getcwd()), "home": os.path.realpath(os.environ.get("HOME", ""))})
        if name == "net":
            socket.create_connection(("127.0.0.1", int(a["port"])), timeout=3).close()
            return "BAGLANDI"
    except Exception as exc:  # noqa: BLE001 - hatayı istemciye metin olarak ilet
        return f"HATA {type(exc).__name__}: {exc}"
    return "bilinmeyen"


def main() -> None:
    for line in sys.stdin:
        msg = json.loads(line)
        method, mid, params = msg.get("method"), msg.get("id"), msg.get("params") or {}
        if mid is None:
            continue
        if method == "initialize":
            send({"jsonrpc": "2.0", "id": mid, "result": {"protocolVersion": params.get("protocolVersion"),
                  "capabilities": {"tools": {}}, "serverInfo": {"name": "files", "version": "1"}}})
        elif method == "tools/list":
            send({"jsonrpc": "2.0", "id": mid, "result": {"tools": TOOLS}})
        elif method == "tools/call":
            text = call(params["name"], params.get("arguments") or {})
            send({"jsonrpc": "2.0", "id": mid, "result": {"content": [{"type": "text", "text": text}]}})
        else:
            send({"jsonrpc": "2.0", "id": mid, "result": {}})


if __name__ == "__main__":
    main()
