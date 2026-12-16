"""OpenAI /responses adaptörü: istek çevirisi ve akış olayları."""
from __future__ import annotations

import json

import httpx

from harness.plugins.llm import ResponsesAdapter, make_adapter
from harness.settings import ProviderSettings


def sse(*events: dict) -> bytes:
    return "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events).encode()


def provider(**kw) -> ProviderSettings:
    return ProviderSettings(id="oa", base_url="http://oa.test/v1", api="responses", models=["m"], **kw)


async def test_request_translation_and_tool_call_stream():
    seen: dict = {}

    def handle(request: httpx.Request) -> httpx.Response:
        seen["path"] = request.url.path
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse(
            {"type": "response.reasoning_summary_text.delta", "delta": "düşünüyorum"},
            {"type": "response.output_text.delta", "delta": "Bakayım. "},
            {"type": "response.output_item.added", "output_index": 1,
             "item": {"type": "function_call", "call_id": "call_9", "name": "read_file", "arguments": ""}},
            {"type": "response.function_call_arguments.delta", "output_index": 1, "delta": '{"path":'},
            {"type": "response.function_call_arguments.delta", "output_index": 1, "delta": '"a.txt"}'},
            {"type": "response.output_item.done", "output_index": 1,
             "item": {"type": "function_call", "call_id": "call_9", "name": "read_file", "arguments": '{"path":"a.txt"}'}},
            {"type": "response.completed", "response": {"usage": {
                "input_tokens": 10, "output_tokens": 5, "total_tokens": 15, "output_tokens_details": {"reasoning_tokens": 3}}}},
        ))

    ad = make_adapter(provider(reasoning_summary="auto"), httpx.MockTransport(handle))
    assert isinstance(ad, ResponsesAdapter)
    chunks: list[dict] = []
    body = {
        "model": "m", "stream": True, "reasoning_effort": "high", "max_tokens": 99,
        "messages": [
            {"role": "system", "content": "sistem"},
            {"role": "user", "content": "merhaba"},
            {"role": "assistant", "content": None, "tool_calls": [
                {"id": "call_1", "type": "function", "function": {"name": "list_dir", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "call_1", "content": "a.txt"},
        ],
        "tools": [{"type": "function", "function": {"name": "read_file", "description": "d", "parameters": {"type": "object"}}}],
        "tool_choice": "auto",
    }
    res = await ad.stream(body, lambda c: chunks.append(c))
    await ad.close()

    assert seen["path"] == "/v1/responses"
    b = seen["body"]
    assert b["instructions"] == "sistem" and b["store"] is False and b["max_output_tokens"] == 99
    assert b["reasoning"] == {"effort": "high", "summary": "auto"}
    assert "messages" not in b and "reasoning_effort" not in b and "max_tokens" not in b
    assert b["tools"] == [{"type": "function", "name": "read_file", "description": "d", "parameters": {"type": "object"}}]
    assert b["input"] == [
        {"role": "user", "content": "merhaba"},
        {"type": "function_call", "call_id": "call_1", "name": "list_dir", "arguments": "{}"},
        {"type": "function_call_output", "call_id": "call_1", "output": "a.txt"},
    ]
    assert res.content == "Bakayım. " and res.reasoning == "düşünüyorum"
    assert res.tool_calls == [{"id": "call_9", "name": "read_file", "arguments": '{"path":"a.txt"}'}]
    assert res.finish_reason == "tool_calls"
    assert res.usage["prompt_tokens"] == 10 and res.usage["completion_tokens"] == 5
    assert {c["type"] for c in chunks} == {"reasoning", "text", "tool_call"}


async def test_effort_none_and_no_summary():
    seen: dict = {}

    def handle(request: httpx.Request) -> httpx.Response:
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse(
            {"type": "response.output_text.delta", "delta": "tamam"}, {"type": "response.completed", "response": {}}))

    ad = make_adapter(provider(reasoning_summary="auto"), httpx.MockTransport(handle))
    res = await ad.stream({"model": "m", "reasoning_effort": "none", "messages": [{"role": "user", "content": "x"}]}, None)
    await ad.close()
    assert seen["body"]["reasoning"] == {"effort": "none"}     # none iken özet istenmez
    assert res.content == "tamam" and res.finish_reason == "stop"
