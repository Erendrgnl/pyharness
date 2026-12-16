"""Dış sistemler için API (``/v1``), ``Authorization: Bearer hk_...`` ile.

    GET  /v1/models
    POST /v1/runs                     {"prompt", "session_id"?, "model"?, "mode"?, "effort"?, "wait"?, "timeout"?, "stream"?}
    GET  /v1/sessions
    GET  /v1/sessions/{id}            ?since=<seq>
    POST /v1/sessions/{id}/messages   {"content"}  (kuyruğa ekler, beklemez)
    POST /v1/sessions/{id}/cancel

API oturumları etkileşimsizdir: ``ask`` modunda onay gereken araçlar reddedilir.
İstenen mod, anahtarın modundan daha geniş yetki veremez.
"""
from __future__ import annotations

import asyncio
import json

from pydantic import BaseModel, Field, ValidationError
from starlette.requests import Request
from starlette.responses import JSONResponse, StreamingResponse

name = "public_api"
inject = ("auth", "http", "agents", "sessions", "llm")

RANK = {"read-only": 0, "ask": 1, "auto": 2}


class RunBody(BaseModel):
    prompt: str = Field(min_length=1)
    session_id: str | None = None
    model: str | None = None
    mode: str | None = None
    effort: str | None = None
    wait: bool = True
    timeout: float = Field(600, gt=0, le=3600)
    stream: bool = False


def _err(status: int, message: str) -> JSONResponse:
    return JSONResponse({"error": {"message": message}}, status_code=status)


async def apply(ctx, config) -> None:
    http = ctx.http

    async def authenticate(request: Request):
        header = request.headers.get("authorization", "")
        token = header[7:].strip() if header.lower().startswith("bearer ") else None
        return await ctx.auth.from_api_key(token)

    def guard(handler):
        async def wrapped(request: Request):
            found = await authenticate(request)
            if found is None:
                return _err(401, "geçersiz ya da eksik API anahtarı")
            user, key = found
            try:
                return await handler(request, user, key)
            except ValidationError as exc:
                return _err(422, str(exc.errors(include_url=False)))
            except (ValueError, json.JSONDecodeError) as exc:
                return _err(400, str(exc))
            except PermissionError as exc:
                return _err(403, str(exc))
        return wrapped

    async def owned(user, sid: str):
        s = await ctx.sessions.get(sid)
        if s is None or s.owner_id != user["id"]:
            return None
        return s

    async def models(request, user, key):
        return JSONResponse({"models": ctx.llm.models(), "default": ctx.llm.default_ref()})

    async def runs(request: Request, user, key):
        body = RunBody.model_validate(await request.json())
        mode = body.mode or key["mode"]
        if mode not in RANK:
            raise ValueError("mode auto, ask ya da read-only olmalı")
        if RANK[mode] > RANK[key["mode"]]:
            raise PermissionError(f"bu anahtar en fazla '{key['mode']}' modunda çalışabilir")
        if body.model:
            ctx.llm.resolve(body.model)
        if body.session_id:
            if await owned(user, body.session_id) is None:
                return _err(404, "oturum bulunamadı")
            agent = await ctx.agents.open(body.session_id)
            if RANK[agent.mode] > RANK[key["mode"]]:
                await ctx.sessions.update(agent.session, mode=mode)
        else:
            agent = await ctx.agents.create(user["id"], origin="api", mode=mode, model=body.model,
                                            title=body.prompt.strip()[:60])
            if body.effort:
                if body.effort not in ("none", "minimal", "low", "medium", "high", "xhigh", "max"):
                    raise ValueError("geçersiz effort")
                await ctx.sessions.update(agent.session, effort=body.effort)

        if body.stream:
            return StreamingResponse(_stream(agent, body), media_type="text/event-stream",
                                     headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})
        if not body.wait:
            agent.followup(body.prompt, source="api")
            return JSONResponse({"session_id": agent.id, "status": "queued"}, status_code=202)
        result = await agent.run(body.prompt, source="api", timeout=body.timeout)
        return JSONResponse(result)

    async def _stream(agent, body: RunBody):
        queue: asyncio.Queue = asyncio.Queue()

        def on_event(session, ev):
            if session.id == agent.id:
                queue.put_nowait(("event", ev))

        def on_chunk(a, chunk):
            if a is agent and chunk.get("type") in ("text", "reasoning"):
                queue.put_nowait(("delta", chunk))

        def on_end(a, finish):
            if a is agent:
                queue.put_nowait(("end", {"status": finish, "output": agent.session.final_text(), "error": agent.last_error}))

        offs = [ctx.root.events.add("session/event", on_event),
                ctx.root.events.add("agent/stream", on_chunk),
                ctx.root.events.add("agent/turn-end", on_end)]
        try:
            yield f"event: session\ndata: {json.dumps({'session_id': agent.id})}\n\n"
            agent.followup(body.prompt, source="api")
            loop = asyncio.get_running_loop()
            deadline = loop.time() + body.timeout
            while True:
                remaining = deadline - loop.time()
                if remaining <= 0:
                    yield f"event: end\ndata: {json.dumps({'status': 'timeout'})}\n\n"
                    break
                try:
                    kind, payload = await asyncio.wait_for(queue.get(), min(remaining, 15))
                except TimeoutError:
                    yield ": keep-alive\n\n"
                    continue
                yield f"event: {kind}\ndata: {json.dumps(payload, ensure_ascii=False, default=str)}\n\n"
                if kind == "end" and not agent.inbox:
                    break
        finally:
            for off in offs:
                off()

    async def list_sessions(request, user, key):
        return JSONResponse({"sessions": await ctx.sessions.list(user["id"])})

    async def get_session(request: Request, user, key):
        s = await owned(user, request.path_params["sid"])
        if s is None:
            return _err(404, "oturum bulunamadı")
        since = int(request.query_params.get("since", "0"))
        agent = ctx.agents.get(s.id)
        return JSONResponse({"meta": s.meta, "status": agent.status if agent else "idle",
                             "output": s.final_text(), "events": s.events[since:]})

    async def post_message(request: Request, user, key):
        s = await owned(user, request.path_params["sid"])
        if s is None:
            return _err(404, "oturum bulunamadı")
        body = await request.json()
        content = str(body.get("content", "")).strip()
        if not content:
            raise ValueError("content boş")
        agent = await ctx.agents.open(s.id)
        return JSONResponse({"message_id": agent.followup(content, source="api")}, status_code=202)

    async def cancel(request: Request, user, key):
        s = await owned(user, request.path_params["sid"])
        if s is None:
            return _err(404, "oturum bulunamadı")
        agent = ctx.agents.get(s.id)
        if agent:
            await agent.cancel()
        return JSONResponse({"ok": True})

    ctx.effect(http.route("/v1/models", guard(models), methods=["GET"]))
    ctx.effect(http.route("/v1/runs", guard(runs), methods=["POST"]))
    ctx.effect(http.route("/v1/sessions", guard(list_sessions), methods=["GET"]))
    ctx.effect(http.route("/v1/sessions/{sid}", guard(get_session), methods=["GET"]))
    ctx.effect(http.route("/v1/sessions/{sid}/messages", guard(post_message), methods=["POST"]))
    ctx.effect(http.route("/v1/sessions/{sid}/cancel", guard(cancel), methods=["POST"]))
