"""Testler için sahte ``claude`` CLI'ı: stdin'den istemi okur, stream-json yazar, aldığı bayrakları günlüğe ekler."""
import json
import os
import sys

args = sys.argv[1:]
sys.stdin.reconfigure(encoding="utf-8")       # gerçek CLI gibi: stdin her platformda UTF-8
prompt = sys.stdin.read()
with open(os.environ["FAKE_CLAUDE_LOG"], "a", encoding="utf-8") as fh:
    fh.write(json.dumps({"args": args, "prompt": prompt, "cwd": os.getcwd(), "key": os.environ.get("ANTHROPIC_API_KEY")}) + "\n")


def out(obj):
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()


mode = os.environ.get("FAKE_CLAUDE_MODE", "ok")
if mode == "resume_missing" and "--resume" in args:
    out({"type": "result", "subtype": "error_during_execution", "is_error": True, "result": "No conversation found with session ID: x"})
    sys.exit(1)
if mode == "crash":
    sys.stderr.write("boom: auth failed\n")
    sys.exit(1)

def delta(d):
    return {"type": "stream_event", "event": {"type": "content_block_delta", "index": 0, "delta": d}}

out({"type": "system", "subtype": "init", "model": "claude-sonnet-5-5", "session_id": "s1"})
out({"type": "stream_event", "event": {"type": "message_start"}})
out(delta({"type": "thinking_delta", "thinking": "önce bakayım. "}))
out(delta({"type": "text_delta", "text": "Merhaba "}))
out({"type": "stream_event", "event": {"type": "message_stop"}})
out({"type": "assistant", "message": {"content": [{"type": "text", "text": "Merhaba "},
     {"type": "tool_use", "name": "Bash", "input": {"command": "ls -la"}}]}})
out({"type": "user", "message": {"content": [{"type": "tool_result", "is_error": True, "content": "izin yok"}]}})
out({"type": "stream_event", "event": {"type": "message_start"}})
out(delta({"type": "text_delta", "text": "dünya"}))
out({"type": "stream_event", "event": {"type": "message_stop"}})
out({"type": "assistant", "message": {"content": [{"type": "text", "text": "dünya"}]}})
out({"type": "result", "subtype": "success", "is_error": False, "result": "Merhaba dünya", "session_id": "s1",
     "total_cost_usd": 0.0123, "num_turns": 2,
     "usage": {"input_tokens": 10, "cache_read_input_tokens": 90, "cache_creation_input_tokens": 0, "output_tokens": 7}})
