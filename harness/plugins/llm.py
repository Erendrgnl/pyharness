"""Model adaptörleri (ctx.llm) ve OpenAI uyumlu streaming istemci.

İç ağdaki OpenAI uyumlu servise (vLLM, DeepSeek, Ollama, LiteLLM vb.) API key ile
``POST {base_url}/chat/completions`` isteği atar (sağlayıcıda ``api: responses`` ise ``/responses``). Yanıt SSE ile akar; metin,
akıl yürütme (``reasoning_content``) ve araç çağrısı parçaları birleştirilir.

Uzantı noktası: ``llm/request`` waterfall'ı istek gövdesini değiştirebilir.
"""
from __future__ import annotations

import asyncio
import json
import logging
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

import httpx

from harness.settings import ProviderSettings

name = "llm"
inject = ()
log = logging.getLogger("harness.llm")

ChunkCallback = Callable[[dict[str, Any]], Awaitable[None] | None]


class LLMError(Exception):
    def __init__(self, message: str, status: int | None = None, retryable: bool = False) -> None:
        super().__init__(message)
        self.status = status
        self.retryable = retryable


@dataclass
class LLMResult:
    content: str = ""
    reasoning: str = ""
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    finish_reason: str | None = None
    usage: dict[str, Any] | None = None
    model: str = ""
    attempts: int = 1


class OpenAICompatAdapter:
    def __init__(self, provider: ProviderSettings, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.provider = provider
        headers = {"Content-Type": "application/json", **provider.extra_headers}
        key = provider.resolved_key()
        if key:
            headers["Authorization"] = f"Bearer {key}"
        self.client = httpx.AsyncClient(
            base_url=provider.base_url.rstrip("/"),
            headers=headers,
            timeout=httpx.Timeout(provider.timeout, connect=15.0),
            verify=provider.verify,
            transport=transport,
            trust_env=False,  # iç ağ: sistem proxy ayarlarını yok say
        )

    async def close(self) -> None:
        await self.client.aclose()

    async def stream(self, body: dict[str, Any], on_chunk: ChunkCallback | None, agent: Any = None) -> LLMResult:
        result = LLMResult(model=body.get("model", ""))
        calls: dict[int, dict[str, Any]] = {}

        async def push(chunk: dict[str, Any]) -> None:
            if on_chunk is not None:
                r = on_chunk(chunk)
                if asyncio.iscoroutine(r):
                    await r

        async with self.client.stream("POST", "/chat/completions", json=body) as resp:
            if resp.status_code >= 400:
                text = (await resp.aread()).decode("utf-8", "replace")[:2000]
                raise LLMError(f"model servisi {resp.status_code} döndü: {text}", resp.status_code,
                               retryable=resp.status_code in (408, 409, 429) or resp.status_code >= 500)
            ctype = resp.headers.get("content-type", "")
            if "text/event-stream" not in ctype:
                # stream desteklemeyen sunucular tek JSON döndürebilir
                data = json.loads(await resp.aread())
                choice = (data.get("choices") or [{}])[0]
                msg = choice.get("message") or {}
                result.content = msg.get("content") or ""
                result.reasoning = msg.get("reasoning_content") or ""
                for i, tc in enumerate(msg.get("tool_calls") or []):
                    fn = tc.get("function") or {}
                    calls[i] = {"id": tc.get("id"), "name": fn.get("name", ""), "arguments": fn.get("arguments") or ""}
                result.finish_reason = choice.get("finish_reason")
                result.usage = data.get("usage")
                if result.reasoning:
                    await push({"type": "reasoning", "text": result.reasoning})
                if result.content:
                    await push({"type": "text", "text": result.content})
            else:
                async for line in resp.aiter_lines():
                    line = line.strip()
                    if not line.startswith("data:"):
                        continue
                    payload = line[5:].strip()
                    if payload == "[DONE]":
                        break
                    try:
                        data = json.loads(payload)
                    except json.JSONDecodeError:
                        continue
                    if data.get("error"):
                        raise LLMError(f"model servisi hata döndü: {data['error']}")
                    if data.get("usage"):
                        result.usage = data["usage"]
                    for choice in data.get("choices") or []:
                        delta = choice.get("delta") or {}
                        if delta.get("reasoning_content"):
                            result.reasoning += delta["reasoning_content"]
                            await push({"type": "reasoning", "text": delta["reasoning_content"]})
                        if delta.get("content"):
                            result.content += delta["content"]
                            await push({"type": "text", "text": delta["content"]})
                        for pos, tc in enumerate(delta.get("tool_calls") or []):
                            idx = tc.get("index", pos)
                            slot = calls.setdefault(idx, {"id": None, "name": "", "arguments": ""})
                            if tc.get("id"):
                                slot["id"] = tc["id"]
                            fn = tc.get("function") or {}
                            if fn.get("name"):
                                slot["name"] += fn["name"]
                            if fn.get("arguments"):
                                slot["arguments"] += fn["arguments"]
                            await push({"type": "tool_call", "index": idx, "name": slot["name"]})
                        if choice.get("finish_reason"):
                            result.finish_reason = choice["finish_reason"]
        for idx in sorted(calls):
            c = calls[idx]
            if not c["name"]:
                continue
            c["id"] = c["id"] or f"call_{uuid.uuid4().hex[:12]}"
            result.tool_calls.append(c)
        return result


def _to_responses_input(messages: list[dict[str, Any]]) -> tuple[str, list[dict[str, Any]]]:
    """Sohbet biçimindeki geçmişi Responses API girdisine çevirir: (instructions, input)."""
    def parts(content: Any, role: str) -> Any:
        if not isinstance(content, list):
            return content or ""
        kind = "output_text" if role == "assistant" else "input_text"
        out = []
        for c in content:
            if c.get("type") == "text":
                out.append({"type": kind, "text": c.get("text", "")})
            elif c.get("type") == "image_url":
                url = c.get("image_url")
                out.append({"type": "input_image", "image_url": url.get("url") if isinstance(url, dict) else url})
        return out

    instructions: list[str] = []
    items: list[dict[str, Any]] = []
    for m in messages:
        role = m.get("role")
        if role == "system":
            instructions.append(m.get("content") or "")
        elif role == "user":
            items.append({"role": "user", "content": parts(m.get("content"), "user")})
        elif role == "assistant":
            if m.get("content"):
                items.append({"role": "assistant", "content": parts(m["content"], "assistant")})
            for tc in m.get("tool_calls") or []:
                fn = tc.get("function") or {}
                items.append({"type": "function_call", "call_id": tc.get("id"), "name": fn.get("name", ""),
                              "arguments": fn.get("arguments") or "{}"})
        elif role == "tool":
            items.append({"type": "function_call_output", "call_id": m.get("tool_call_id"),
                          "output": m.get("content") or ""})
    return "\n\n".join(i for i in instructions if i), items


class ResponsesAdapter(OpenAICompatAdapter):
    """OpenAI ``POST {base_url}/responses`` (durumsuz: ``store=false``, her turda tam geçmiş gönderilir).

    Ajanın geri kalanı sohbet biçimiyle çalışır; istek gövdesi ve yanıt olayları burada çevrilir.
    """

    async def stream(self, body: dict[str, Any], on_chunk: ChunkCallback | None, agent: Any = None) -> LLMResult:
        result = LLMResult(model=body.get("model", ""))
        calls: dict[int, dict[str, Any]] = {}

        async def push(chunk: dict[str, Any]) -> None:
            if on_chunk is not None:
                r = on_chunk(chunk)
                if asyncio.iscoroutine(r):
                    await r

        rest = {k: v for k, v in body.items() if k not in ("messages", "tools", "tool_choice", "stream", "max_tokens",
                                                            "reasoning_effort", "stream_options")}
        instructions, items = _to_responses_input(body.get("messages") or [])
        req: dict[str, Any] = {**rest, "input": items, "stream": True, "store": False}
        if instructions:
            req["instructions"] = instructions
        if body.get("tools"):
            req["tools"] = [{"type": "function", **t["function"]} if t.get("type") == "function" and "function" in t else t
                            for t in body["tools"]]
            req["tool_choice"] = body.get("tool_choice", "auto")
        if body.get("max_tokens"):
            req["max_output_tokens"] = body["max_tokens"]
        reasoning = dict(req.get("reasoning") or {})
        if body.get("reasoning_effort"):
            reasoning["effort"] = body["reasoning_effort"]
        if self.provider.reasoning_summary and reasoning.get("effort") not in (None, "none"):
            reasoning.setdefault("summary", self.provider.reasoning_summary)
        if reasoning:
            req["reasoning"] = reasoning

        async with self.client.stream("POST", "/responses", json=req) as resp:
            if resp.status_code >= 400:
                text = (await resp.aread()).decode("utf-8", "replace")[:2000]
                raise LLMError(f"model servisi {resp.status_code} döndü: {text}", resp.status_code,
                               retryable=resp.status_code in (408, 409, 429) or resp.status_code >= 500)
            async for line in resp.aiter_lines():
                line = line.strip()
                if not line.startswith("data:"):
                    continue
                payload = line[5:].strip()
                if payload == "[DONE]":
                    break
                try:
                    ev = json.loads(payload)
                except json.JSONDecodeError:
                    continue
                t = ev.get("type", "")
                if t == "response.output_text.delta" and ev.get("delta"):
                    result.content += ev["delta"]
                    await push({"type": "text", "text": ev["delta"]})
                elif t in ("response.reasoning_summary_text.delta", "response.reasoning_text.delta") and ev.get("delta"):
                    result.reasoning += ev["delta"]
                    await push({"type": "reasoning", "text": ev["delta"]})
                elif t == "response.reasoning_summary_part.added" and result.reasoning:
                    result.reasoning += "\n\n"
                elif t == "response.output_item.added" and (ev.get("item") or {}).get("type") == "function_call":
                    it = ev["item"]
                    idx = ev.get("output_index", len(calls))
                    calls[idx] = {"id": it.get("call_id"), "name": it.get("name", ""), "arguments": it.get("arguments") or ""}
                    await push({"type": "tool_call", "index": idx, "name": calls[idx]["name"]})
                elif t == "response.function_call_arguments.delta":
                    slot = calls.get(ev.get("output_index"))
                    if slot is not None:
                        slot["arguments"] += ev.get("delta") or ""
                elif t == "response.output_item.done" and (ev.get("item") or {}).get("type") == "function_call":
                    it = ev["item"]
                    slot = calls.setdefault(ev.get("output_index", len(calls)), {"id": None, "name": "", "arguments": ""})
                    slot["id"] = it.get("call_id") or slot["id"]
                    slot["name"] = it.get("name") or slot["name"]
                    slot["arguments"] = it.get("arguments") or slot["arguments"]
                elif t in ("response.completed", "response.incomplete"):
                    r = ev.get("response") or {}
                    u = r.get("usage") or {}
                    if u:
                        result.usage = {"prompt_tokens": u.get("input_tokens", 0), "completion_tokens": u.get("output_tokens", 0),
                                        "total_tokens": u.get("total_tokens", 0),
                                        "completion_tokens_details": {"reasoning_tokens": (u.get("output_tokens_details") or {}).get("reasoning_tokens", 0)}}
                    if (r.get("incomplete_details") or {}).get("reason") == "max_output_tokens":
                        result.finish_reason = "length"
                elif t in ("response.failed", "error"):
                    err = (ev.get("response") or {}).get("error") or ev.get("error") or ev
                    raise LLMError(f"model servisi hata döndü: {err}")
        for idx in sorted(calls):
            c = calls[idx]
            if not c["name"]:
                continue
            c["id"] = c["id"] or f"call_{uuid.uuid4().hex[:12]}"
            result.tool_calls.append(c)
        if result.finish_reason != "length":
            result.finish_reason = "tool_calls" if result.tool_calls else "stop"
        return result


def make_adapter(p: ProviderSettings, transport: httpx.AsyncBaseTransport | None = None) -> OpenAICompatAdapter:
    if p.api == "claudecode":
        from harness.plugins.claudecode import ClaudeCodeAdapter
        return ClaudeCodeAdapter(p, transport)  # type: ignore[return-value]
    return (ResponsesAdapter if p.api == "responses" else OpenAICompatAdapter)(p, transport)


class LLMService:
    def __init__(self, ctx, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.ctx = ctx
        self.transport = transport
        self.adapters: dict[str, OpenAICompatAdapter] = {}
        self._retired: list[OpenAICompatAdapter] = []
        for p in ctx.settings.llm.providers:
            self.adapters[p.id] = make_adapter(p, transport)

    async def close(self) -> None:
        for a in [*self.adapters.values(), *self._retired]:
            await a.close()

    def reload(self) -> None:
        """``settings.llm.providers`` değiştiyse adaptörleri yeniden kurar (yeniden başlatma gerekmez).

        Değişmeyen sağlayıcının adaptörü korunur. Değişen/silinenler hemen kapatılmaz: akmakta olan istek bitsin
        diye ``close()``'a kadar bekletilir.
        """
        new: dict[str, OpenAICompatAdapter] = {}
        for p in self.ctx.settings.llm.providers:
            old = self.adapters.get(p.id)
            if old is not None and old.provider.model_dump() == p.model_dump():
                new[p.id] = old
            else:
                new[p.id] = make_adapter(p, self.transport)
        self._retired.extend(a for pid, a in self.adapters.items() if new.get(pid) is not a)
        self.adapters = new

    def models(self) -> list[dict[str, str]]:
        out = []
        for pid, a in self.adapters.items():
            for m in a.provider.models:
                out.append({"ref": f"{pid}/{m}", "provider": pid, "model": m})
        return out

    def context_window(self, ref: str | None) -> int | None:
        """Modelin ayarlarda tanımlı bağlam penceresi (token); tanımsızsa None."""
        try:
            adapter, model = self.resolve(ref)
        except LLMError:
            return None
        return adapter.provider.context_windows.get(model)

    def default_ref(self) -> str | None:
        if self.ctx.settings.llm.default:
            return self.ctx.settings.llm.default
        ms = self.models()
        return ms[0]["ref"] if ms else None

    def resolve(self, ref: str | None) -> tuple[OpenAICompatAdapter, str]:
        ref = ref or self.default_ref()
        if not ref:
            raise LLMError("hiç model tanımlı değil; config.yaml içindeki llm.providers bölümünü doldurun")
        if "/" in ref:
            pid, model = ref.split("/", 1)
            if pid in self.adapters:
                return self.adapters[pid], model
        for a in self.adapters.values():
            if ref in a.provider.models:
                return a, ref
        raise LLMError(f"model bulunamadı: {ref}")

    async def complete(
        self,
        model_ref: str | None,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        on_chunk: ChunkCallback | None = None,
        *,
        attempts: int = 3,
        effort: str | None = None,
        agent: Any = None,
    ) -> LLMResult:
        adapter, model = self.resolve(model_ref)
        body: dict[str, Any] = {"model": model, "messages": messages, "stream": True, **adapter.provider.extra_body}
        if effort:  # oturumdan seçilen akıl yürütme düzeyi, sağlayıcının extra_body değerini ezer
            body["reasoning_effort"] = effort
        if tools:
            body["tools"] = tools
            body.setdefault("tool_choice", "auto")
        if adapter.provider.max_tokens:
            body["max_tokens"] = adapter.provider.max_tokens
        body = await self.ctx.waterfall("llm/request", body, final=lambda b: b)

        delay = 1.0
        streamed = False

        async def guarded(chunk: dict[str, Any]) -> None:
            nonlocal streamed
            streamed = True
            if on_chunk is not None:
                r = on_chunk(chunk)
                if asyncio.iscoroutine(r):
                    await r

        for attempt in range(1, attempts + 1):
            try:
                result = await adapter.stream(body, guarded, agent)
                result.attempts = attempt
                return result
            except LLMError as exc:
                if not exc.retryable or streamed or attempt == attempts:
                    raise
                log.warning("model isteği tekrar denenecek (%s/%s): %s", attempt, attempts, exc)
            except (httpx.ConnectError, httpx.ReadTimeout, httpx.RemoteProtocolError) as exc:
                if streamed or attempt == attempts:
                    raise LLMError(f"model servisine ulaşılamadı: {exc!r}", retryable=True) from exc
                log.warning("bağlantı hatası, tekrar denenecek: %r", exc)
            await asyncio.sleep(delay)
            delay *= 2
        raise LLMError("ulaşılamaz")


async def apply(ctx, config) -> None:
    service = LLMService(ctx, ctx.root.services.get("llm_transport"))
    ctx.effect(service.close)
    await ctx.provide("llm", service)
