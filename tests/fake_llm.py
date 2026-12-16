"""Testler için senaryolu, OpenAI uyumlu sahte model servisi (httpx MockTransport)."""
from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import httpx

Step = dict[str, Any] | Callable[[dict[str, Any]], dict[str, Any]]


def text(content: str) -> dict[str, Any]:
    return {"content": content}


def call(name: str, **arguments: Any) -> dict[str, Any]:
    return {"tool_calls": [{"name": name, "arguments": arguments}]}


class FakeLLM:
    def __init__(self, script: list[Step] | None = None) -> None:
        self.script: list[Step] = list(script or [])
        self.requests: list[dict[str, Any]] = []
        self.auth_headers: list[str | None] = []
        self.transport = httpx.MockTransport(self._handle)

    def _handle(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.requests.append(body)
        self.auth_headers.append(request.headers.get("authorization"))
        step = self.script.pop(0) if self.script else text("tamam")
        if callable(step):
            step = step(body)
        if step.get("status"):                       # hata yanıtı: {"status": 400, "error": "..."}
            return httpx.Response(step["status"], text=step.get("error", ""))
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=self._sse(step))

    @staticmethod
    def _sse(step: dict[str, Any]) -> bytes:
        lines = []
        if step.get("reasoning"):
            lines.append({"choices": [{"index": 0, "delta": {"reasoning_content": step["reasoning"]}}]})
        content = step.get("content") or ""
        for i in range(0, len(content), 5):
            lines.append({"choices": [{"index": 0, "delta": {"content": content[i:i + 5]}}]})
        for idx, tc in enumerate(step.get("tool_calls") or []):
            args = json.dumps(tc["arguments"], ensure_ascii=False)
            half = len(args) // 2
            lines.append({"choices": [{"index": 0, "delta": {"tool_calls": [
                {"index": idx, "id": f"call_{idx}_{tc['name']}", "type": "function",
                 "function": {"name": tc["name"], "arguments": args[:half]}}]}}]})
            lines.append({"choices": [{"index": 0, "delta": {"tool_calls": [
                {"index": idx, "function": {"arguments": args[half:]}}]}}]})
        finish = "tool_calls" if step.get("tool_calls") else "stop"
        lines.append({"choices": [{"index": 0, "delta": {}, "finish_reason": finish}],
                      "usage": {"prompt_tokens": step.get("prompt_tokens", 10), "completion_tokens": 5}})
        out = "".join(f"data: {json.dumps(x, ensure_ascii=False)}\n\n" for x in lines) + "data: [DONE]\n\n"
        return out.encode()
