"""Testler için küçük bir stdio MCP sunucusu (satır başına bir JSON-RPC mesajı).

Araçlar: echo (salt okunur ipucu var), add_note (yazan araç), boom (isError döner),
die (süreci öldürür), env_probe (var="@cwd" çalışma dizinini döndürür).
"""
from __future__ import annotations

import json
import os
import sys

TOOLS = [
    {"name": "echo", "description": "Metni geri döndürür.",
     "inputSchema": {"$schema": "http://json-schema.org/draft-07/schema#", "type": "object",
                     "properties": {"text": {"type": "string"}}, "required": ["text"]},
     "annotations": {"readOnlyHint": True}},
    {"name": "add_note", "description": "Not ekler.",
     "inputSchema": {"type": "object", "properties": {"note": {"type": "string"}}}},
    {"name": "boom", "description": "Hata döner.", "inputSchema": {"type": "object"}},
    {"name": "die", "description": "Süreci sonlandırır.", "inputSchema": {"type": "object"}},
    {"name": "env_probe", "description": "Ortam değişkenini okur.",
     "inputSchema": {"type": "object", "properties": {"var": {"type": "string"}}},
     "annotations": {"readOnlyHint": True}},
]


def send(msg: dict) -> None:
    sys.stdout.write(json.dumps(msg) + "\n")
    sys.stdout.flush()


def main() -> None:
    for line in sys.stdin:
        msg = json.loads(line)
        method, mid, params = msg.get("method"), msg.get("id"), msg.get("params") or {}
        if mid is None:
            continue  # bildirimler
        if method == "initialize":
            send({"jsonrpc": "2.0", "id": mid, "result": {
                "protocolVersion": params.get("protocolVersion"), "capabilities": {"tools": {}},
                "serverInfo": {"name": "fake", "version": "1"}, "instructions": "Sahte sunucu."}})
        elif method == "ping":
            send({"jsonrpc": "2.0", "id": mid, "result": {}})
        elif method == "tools/list":
            send({"jsonrpc": "2.0", "id": mid, "result": {"tools": TOOLS}})
        elif method == "tools/call":
            name, args = params["name"], params.get("arguments") or {}
            if name == "echo":
                result = {"content": [{"type": "text", "text": f"echo: {args.get('text')}"}]}
            elif name == "add_note":
                result = {"content": [{"type": "text", "text": f"not eklendi: {args.get('note')}"}]}
            elif name == "boom":
                result = {"content": [{"type": "text", "text": "patladı"}], "isError": True}
            elif name == "env_probe":
                result = {"content": [{"type": "text", "text": os.getcwd() if args.get("var") == "@cwd" else os.environ.get(args.get("var", ""), "<yok>")}]}
            elif name == "die":
                os._exit(1)
            else:
                send({"jsonrpc": "2.0", "id": mid, "error": {"code": -32602, "message": "bilinmeyen araç"}})
                continue
            send({"jsonrpc": "2.0", "id": mid, "result": result})
        else:
            send({"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": "yok"}})


if __name__ == "__main__":
    main()
