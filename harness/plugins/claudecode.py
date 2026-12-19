"""Claude Code sağlayıcısı: sohbet modeli olarak yerel ``claude`` CLI'ını çalıştırır.

``config.yaml``'da ``api: claudecode`` olan bir sağlayıcı model menüsünde ``claudecode/<model>`` olarak görünür.
Her tur için ``claude -p --output-format stream-json`` çalıştırılır; Claude Code kendi araç döngüsünü kendisi yürütür
(Bash, Read, Edit, …), harness yalnızca arayüz, oturum ve izin katmanıdır:

* metin ve düşünce akışı sohbete canlı akar, araç kullanımı akıl yürütme kutusunda ``▸ Bash: ls`` gibi satırlarla görünür;
* oturum, harness oturum kimliğinden türetilen sabit bir UUID ile ``--session-id`` / ``--resume`` üzerinden sürer;
* izin modları Claude Code izin modlarına çevrilir; "Sor" ve (``allow_bypass`` kapalıyken) "Tam yetki" modunda onay
  gereken işlemler ``--permission-prompt-tool`` ile bu eklentinin MCP köprüsüne (``/mcp/claudecode/<jeton>``) gelir ve
  web arayüzünde onay kartı olarak çıkar.

Sistem talimatı: oturumlu turlarda Claude Code'un kendi sistem prompt'unun sonuna kısa bir PyHarness ortam notu ve (varsa)
alt ajan profilinin talimatı eklenir (``--append-system-prompt-file``); oturumsuz düz çağrılarda (özetleme vb.) isteğin
sistem mesajı Claude Code'un sistem prompt'unun yerine geçer (``--system-prompt-file``). Metin geçici bir dosyayla
verilir: Windows'ta ``claude.cmd`` üzerinden çok satırlı/tırnaklı argüman güvenle geçmez.

Harness araçları (``web_search``, ``decide``, harness MCP sunucuları, skill'ler) Claude Code'a verilmez; yol koruması
(``path_guard``) ve harness sandbox'ı Claude Code'un kendi araçlarını kapsamaz (bkz. docs/security.md).
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import secrets
import tempfile
import uuid
from pathlib import Path
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from harness.compat import IS_WINDOWS, kill_tree, resolve_command
from harness.plugins.llm import ChunkCallback, LLMError, LLMResult
from harness.settings import ProviderSettings

name = "claudecode"
inject = ("http", "approval")
log = logging.getLogger("harness.claudecode")

MCP_SERVER = "harness"
APPROVE_TOOL = f"mcp__{MCP_SERVER}__approve"
READ_ONLY_TOOLS = "Read,Grep,Glob,WebSearch,WebFetch"
CLAUDE_EFFORTS = {"low", "medium", "high", "xhigh", "max"}   # none/minimal: Claude Code'un varsayılanı kullanılır
LINE_LIMIT = 256 * 1024 * 1024
SEED_ID = "claude-code"

# çalışan tur jetonu -> ajan; köprü yalnızca tur sürerken geçerlidir
_RUNS: dict[str, Any] = {}
_STATE: dict[str, Any] = {"approval": None}


# ----------------------------------------------------------------------------- adaptör
def describe_tool(name_: str, args: Any) -> str:
    """Araç çağrısının tek satırlık özeti (akıl yürütme kutusunda gösterilir)."""
    if not isinstance(args, dict):
        return name_
    for key in ("command", "file_path", "path", "pattern", "url", "query", "description", "prompt"):
        v = args.get(key)
        if isinstance(v, str) and v:
            v = " ".join(v.split())
            return f"{name_}: {v[:160]}{'…' if len(v) > 160 else ''}"
    return name_


def _text_of(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(c.get("text", "") for c in content if isinstance(c, dict) and c.get("type") == "text")
    return ""


def pending_prompt(messages: list[dict[str, Any]]) -> str:
    """Son asistan mesajından sonra gelen kullanıcı mesajları (kuyruğa eklenenler dahil)."""
    out: list[str] = []
    for m in reversed(messages):
        if m.get("role") == "assistant":
            break
        if m.get("role") == "user":
            out.append(_text_of(m.get("content")))
    return "\n\n".join(t for t in reversed(out) if t).strip()


ENV_NOTE = (
    "# Ortam: PyHarness\n"
    "- PyHarness web sohbetinde, kullanıcının çalışma dizininde çalışıyorsun; yanıtların Markdown olarak gösterilir "
    "(tablo, sözdizimi renkli kod, ```mermaid``` diyagramları).\n"
    "- Çalışma dizinindeki görsel/videoları `![açıklama](göreli/yol.png)` ile sohbette satır içinde gösterebilirsin "
    "(video için de aynı söz dizimi oynatıcı açar).\n"
    "- PyHarness'in kendi araçları (present_file, send_file, web_search, harness MCP sunucuları, skill'ler) sende yok; "
    "yalnızca kendi Claude Code araçlarını kullan."
)


def system_text(messages: list[dict[str, Any]], agent: Any) -> str:
    """Claude Code'a verilecek sistem metni (bkz. modül açıklaması)."""
    if agent is None:
        return "\n\n".join(_text_of(m.get("content")) for m in messages if m.get("role") == "system").strip()
    parts = [ENV_NOTE]
    prof = getattr(agent, "profile", None)
    if prof and prof.get("instructions"):
        parts.insert(0, f"# Rolün: {prof['name']}\n{prof['instructions']}")
    return "\n\n".join(parts)


def claude_session_id(harness_session: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"pyharness-session:{harness_session}"))


class ClaudeCodeAdapter:
    """``OpenAICompatAdapter`` ile aynı arayüz (provider / stream / close)."""

    def __init__(self, provider: ProviderSettings, transport: Any = None) -> None:
        self.provider = provider

    async def close(self) -> None:
        return None

    # --- komut satırı
    def _argv(self, body: dict[str, Any], agent: Any, session_flag: list[str] | None, token: str | None,
              system_file: str | None = None) -> list[str]:
        p = self.provider
        cmd = [resolve_command(p.cli_command), "-p", "--output-format", "stream-json", "--verbose", "--include-partial-messages"]
        model = body.get("model")
        if model and model != "default":
            cmd += ["--model", model]
        effort = body.get("reasoning_effort")
        if effort in CLAUDE_EFFORTS:
            cmd += ["--effort", effort]
        if p.restricted:
            cmd.append("--restricted")
        if agent is None or session_flag is None:         # oturumsuz düz çağrı (özetleme, bağlantı testi): araç yok
            cmd += ["--no-session-persistence", "--tools", ""]
            if system_file:
                cmd += ["--system-prompt-file", system_file]
        else:
            cmd += session_flag
            if system_file:
                cmd += ["--append-system-prompt-file", system_file]
            mode = agent.mode
            if mode == "read-only":
                cmd += ["--permission-mode", "dontAsk", "--tools", READ_ONLY_TOOLS, "--allowedTools", READ_ONLY_TOOLS]
            elif mode == "auto" and p.allow_bypass and not p.restricted:
                cmd += ["--permission-mode", "bypassPermissions"]
            else:
                cmd += ["--permission-mode", "manual" if mode == "ask" else "acceptEdits"]
                if token:
                    url = f"{self._bridge_base(agent)}/mcp/claudecode/{token}"
                    cfg = {"mcpServers": {MCP_SERVER: {"type": "http", "url": url}}}
                    cmd += ["--mcp-config", json.dumps(cfg), "--permission-prompt-tool", APPROVE_TOOL]
        return cmd + list(p.cli_args)

    def _bridge_base(self, agent: Any) -> str:
        if self.provider.bridge_url:
            return self.provider.bridge_url.rstrip("/")
        return f"http://127.0.0.1:{agent.ctx.settings.server.port}"

    def _env(self) -> dict[str, str]:
        env = {**os.environ, **self.provider.cli_env}
        env.pop("CLAUDECODE", None)                       # iç içe oturum uyarısını önle
        key = self.provider.resolved_key()
        if key:
            env["ANTHROPIC_API_KEY"] = key
        return env

    # --- çalıştırma
    async def stream(self, body: dict[str, Any], on_chunk: ChunkCallback | None, agent: Any = None) -> LLMResult:
        messages = body.get("messages") or []
        prompt = pending_prompt(messages)
        if not prompt:
            raise LLMError("Claude Code'a gönderilecek kullanıcı mesajı yok")

        async def push(chunk: dict[str, Any]) -> None:
            if on_chunk is not None:
                r = on_chunk(chunk)
                if asyncio.iscoroutine(r):
                    await r

        token = secrets.token_urlsafe(24) if agent is not None else None
        if token:
            _RUNS[token] = agent
        system_file = _write_temp(system_text(messages, agent))
        try:
            if agent is None:
                return await self._run_once(body, prompt, None, None, None, push, system_file)
            sid = claude_session_id(agent.id)
            resumed = any(m.get("role") == "assistant" for m in messages)
            flags = [["--resume", sid], ["--session-id", sid]]
            first, second = (flags[0], flags[1]) if resumed else (flags[1], flags[0])
            try:
                return await self._run_once(body, prompt, agent, first, token, push, system_file)
            except _SessionMismatch:
                # tahmin yanlıştı (oturum var/yok): diğer bayrakla bir kez daha dene
                return await self._run_once(body, prompt, agent, second, token, push, system_file)
        finally:
            if token:
                _RUNS.pop(token, None)
            if system_file:
                with contextlib.suppress(OSError):
                    os.unlink(system_file)

    async def _run_once(self, body, prompt, agent, session_flag, token, push, system_file=None) -> LLMResult:
        cmd = self._argv(body, agent, session_flag, token, system_file)
        cwd = str(agent.workspace) if agent is not None else None
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                cwd=cwd, env=self._env(), limit=LINE_LIMIT)
        except FileNotFoundError as exc:
            raise LLMError(f"Claude Code komutu bulunamadı: {self.provider.cli_command!r} "
                           "(sağlayıcıda cli_command ile tam yolu verin)") from exc
        stderr_buf: list[bytes] = []

        async def drain_stderr() -> None:
            assert proc.stderr is not None
            async for line in proc.stderr:
                stderr_buf.append(line)
                del stderr_buf[:-200]

        err_task = asyncio.create_task(drain_stderr())
        state = _StreamState(LLMResult(model=body.get("model", "")), push)
        try:
            assert proc.stdin is not None and proc.stdout is not None
            proc.stdin.write(prompt.encode("utf-8"))
            await proc.stdin.drain()
            proc.stdin.close()
            async with asyncio.timeout(self.provider.timeout):
                async for raw in proc.stdout:
                    line = raw.decode("utf-8", "replace").strip()
                    if not line:
                        continue
                    try:
                        ev = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    await state.handle(ev)
                await proc.wait()
        except TimeoutError as exc:
            raise LLMError(f"Claude Code {self.provider.timeout:.0f} sn içinde bitmedi") from exc
        finally:
            if proc.returncode is None:
                if IS_WINDOWS:
                    kill_tree(proc)        # claude.cmd → node: tüm ağaç
                else:
                    proc.kill()
                await proc.wait()
            await asyncio.gather(err_task, return_exceptions=True)

        err_text = b"".join(stderr_buf).decode("utf-8", "replace").strip()
        res = state.result
        if state.final is None:
            if not state.produced and session_flag and _looks_like_session_error(err_text):
                raise _SessionMismatch(err_text)
            raise LLMError(f"Claude Code sonuç döndürmeden bitti (çıkış kodu {proc.returncode}): {err_text[-800:] or '-'}")
        if state.final.get("is_error"):
            msg = str(state.final.get("result") or state.final.get("subtype") or err_text or "bilinmeyen hata")
            if not state.produced and session_flag and _looks_like_session_error(msg + err_text):
                raise _SessionMismatch(msg)
            raise LLMError(f"Claude Code hata döndürdü: {msg[:800]}")
        res.content = str(state.final.get("result") or res.content or "")
        res.finish_reason = "length" if state.final.get("subtype") == "error_max_turns" else "stop"
        u = state.final.get("usage") or {}
        prompt_tokens = int(u.get("input_tokens", 0)) + int(u.get("cache_read_input_tokens", 0)) + int(u.get("cache_creation_input_tokens", 0))
        res.usage = {"prompt_tokens": prompt_tokens, "completion_tokens": int(u.get("output_tokens", 0)),
                     "total_tokens": prompt_tokens + int(u.get("output_tokens", 0)),
                     "cost_usd": state.final.get("total_cost_usd"), "num_turns": state.final.get("num_turns"),
                     "claude_session_id": state.final.get("session_id")}
        return res


def _write_temp(text: str) -> str | None:
    if not text:
        return None
    fd, path = tempfile.mkstemp(prefix="pyharness-cc-", suffix=".md")
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    return path


class _SessionMismatch(Exception):
    """--resume / --session-id tahmini tutmadı."""


def _looks_like_session_error(text: str) -> bool:
    t = text.lower()
    return "session" in t and any(k in t for k in ("not found", "no conversation", "already in use", "already exists", "in use"))


class _StreamState:
    """``stream-json`` olaylarını sohbet parçalarına çevirir."""

    def __init__(self, result: LLMResult, push) -> None:
        self.result = result
        self.push = push
        self.final: dict[str, Any] | None = None
        self.produced = False
        self._streamed_text = False     # bu mesajda kısmi metin akışı geldi mi (tekrar yazmamak için)

    async def _text(self, t: str, partial: bool = True) -> None:
        self.produced = True
        self._streamed_text = self._streamed_text or partial
        await self.push({"type": "text", "text": t})

    async def _note(self, t: str) -> None:
        self.produced = True
        self.result.reasoning += t
        await self.push({"type": "reasoning", "text": t})

    async def handle(self, ev: dict[str, Any]) -> None:
        t = ev.get("type")
        if t == "system" and ev.get("subtype") == "init":
            self.result.model = ev.get("model") or self.result.model
        elif t == "stream_event":
            await self._partial(ev.get("event") or {})
        elif t == "assistant":
            content = (ev.get("message") or {}).get("content") or []
            for c in content:
                if c.get("type") == "tool_use":
                    await self._note(f"▸ {describe_tool(c.get('name', '?'), c.get('input'))}\n")
                elif c.get("type") == "text" and not self._streamed_text and c.get("text"):
                    await self._text(c["text"], partial=False)   # kısmi akış kapalıysa metin burada gelir
        elif t == "user":
            for c in (ev.get("message") or {}).get("content") or []:
                if isinstance(c, dict) and c.get("type") == "tool_result" and c.get("is_error"):
                    await self._note(f"  ↳ hata: {' '.join(_text_of(c.get('content')).split())[:200]}\n")
        elif t == "result":
            self.final = ev

    async def _partial(self, e: dict[str, Any]) -> None:
        et = e.get("type")
        if et == "message_start":
            self._streamed_text = False
        elif et == "content_block_delta":
            d = e.get("delta") or {}
            if d.get("type") == "text_delta" and d.get("text"):
                await self._text(d["text"])
            elif d.get("type") == "thinking_delta" and d.get("thinking"):
                await self._note(d["thinking"])
        elif et == "message_stop" and self._streamed_text:
            await self.push({"type": "text", "text": "\n\n"})


# ----------------------------------------------------------------------------- onay köprüsü (MCP, streamable HTTP)
def _rpc_ok(rid: Any, result: Any) -> JSONResponse:
    return JSONResponse({"jsonrpc": "2.0", "id": rid, "result": result})


def _rpc_err(rid: Any, code: int, message: str) -> JSONResponse:
    return JSONResponse({"jsonrpc": "2.0", "id": rid, "error": {"code": code, "message": message}})


APPROVE_SCHEMA = {
    "type": "object",
    "properties": {"tool_name": {"type": "string"}, "input": {"type": "object"}, "tool_use_id": {"type": "string"}},
    "required": ["tool_name", "input"],
}


ORIGIN_NAMES = {"project": "proje", "api": "API", "schedule": "zamanlanmış görev", "subagent": "alt ajan", "web": "web"}


def noninteractive_message(agent) -> str:
    """Etkileşimsiz oturumda reddedilen izin isteğinin nedeni: oturumun (ve kök oturumun) kaynağını söyler."""
    origin = agent.session.meta.get("origin") or "?"
    root = agent
    while getattr(root, "parent", None) is not None:
        root = root.parent
    root_origin = root.session.meta.get("origin") or "?"
    where = ORIGIN_NAMES.get(origin, origin)
    if root is not agent and root_origin != origin:
        where += f", kök oturum: {ORIGIN_NAMES.get(root_origin, root_origin)}"
    fix = "sağlayıcıda allow_bypass: true verip oturumu 'auto' modda başlatın"
    if root_origin == "project":
        fix = "config.yaml'da Claude Code sağlayıcısına allow_bypass: true ekleyin ya da projeyi 'ask' modunda çalıştırın"
    return f"onay gerekiyor ama oturum etkileşimsiz (kaynak: {where}); {fix}"


async def decide_permission(agent, tool_name: str, tool_input: Any, use_id: str | None) -> dict[str, Any]:
    """Claude Code'un izin sorusunu harness onayına çevirir; ``{"behavior": allow|deny, ...}`` döner."""
    from harness.plugins.approval import TOOL_CHOICES

    key = f"claude:{tool_name}"
    if agent.mode == "read-only":
        return {"behavior": "deny", "message": "oturum salt okunur modda"}
    if key in agent.session_allowed:
        return {"behavior": "allow", "updatedInput": tool_input}
    if not agent.interactive:
        return {"behavior": "deny", "message": noninteractive_message(agent)}
    service = _STATE["approval"]
    if service is None:
        return {"behavior": "deny", "message": "onay servisi kapalı"}
    decision = await service.ask(agent, kind="tool", title=f"Claude Code: {tool_name}", detail=tool_input,
                                 choices=TOOL_CHOICES, call_id=use_id)
    if decision == "allow_session":
        agent.session_allowed.add(key)
    if decision in ("allow", "allow_session"):
        return {"behavior": "allow", "updatedInput": tool_input}
    return {"behavior": "deny", "message": "kullanıcı reddetti" if decision == "deny" else "onay zaman aşımına uğradı"}


async def bridge(request: Request) -> Response:
    agent = _RUNS.get(request.path_params["token"])
    if agent is None:
        return Response("bulunamadı", status_code=404)
    if request.method != "POST":
        return Response(status_code=405, headers={"Allow": "POST"})
    try:
        msg = await request.json()
    except ValueError:
        return _rpc_err(None, -32700, "geçersiz JSON")
    method, rid, params = msg.get("method"), msg.get("id"), msg.get("params") or {}
    if rid is None:                                        # bildirim
        return Response(status_code=202)
    if method == "initialize":
        return _rpc_ok(rid, {"protocolVersion": params.get("protocolVersion") or "2025-03-26",
                             "capabilities": {"tools": {}}, "serverInfo": {"name": "pyharness", "version": "1"}})
    if method == "ping":
        return _rpc_ok(rid, {})
    if method == "tools/list":
        return _rpc_ok(rid, {"tools": [{"name": "approve", "description": "Claude Code izin istekleri için onay kartı gösterir.",
                                        "inputSchema": APPROVE_SCHEMA}]})
    if method == "tools/call":
        args = params.get("arguments") or {}
        if params.get("name") != "approve":
            return _rpc_err(rid, -32602, "bilinmeyen araç")
        verdict = await decide_permission(agent, str(args.get("tool_name", "?")), args.get("input") or {}, args.get("tool_use_id"))
        return _rpc_ok(rid, {"content": [{"type": "text", "text": json.dumps(verdict, ensure_ascii=False)}]})
    return _rpc_err(rid, -32601, f"desteklenmeyen yöntem: {method}")


# ----------------------------------------------------------------------------- skill (kullanıcıya bir kez eklenir)
SKILL_DIR = Path(__file__).resolve().parent.parent / "builtin_skills" / SEED_ID


def load_skill():
    from harness.plugins.skills import Skill, parse_skill_md
    meta, body = parse_skill_md((SKILL_DIR / "SKILL.md").read_text(encoding="utf-8"))
    files = {p.relative_to(SKILL_DIR).as_posix(): p.read_text(encoding="utf-8")
             for p in sorted(SKILL_DIR.rglob("*.md")) if p.name != "SKILL.md"}
    return Skill(SEED_ID, meta["description"], body, files)


async def apply(ctx, config) -> None:
    _STATE["approval"] = ctx.approval

    def reset() -> None:
        _STATE["approval"] = None
        _RUNS.clear()

    ctx.effect(reset)
    ctx.effect(ctx.http.route("/mcp/claudecode/{token}", bridge, methods=["POST", "GET", "DELETE"]))

    seed_file = ctx.data_dir / "builtin_skills.json"

    def seeded() -> dict[str, list[int]]:
        try:
            return json.loads(seed_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    async def seed_skill(agent) -> None:
        skills = ctx.get("skills")
        if skills is None or agent.parent is not None:
            return
        if not any(p.api == "claudecode" for p in ctx.settings.llm.providers):
            return
        uid = agent.session.owner_id
        done = seeded()
        if uid in done.get(SEED_ID, []):
            return
        try:
            if skills.store.get(uid, SEED_ID) is None:
                skills.store.put(uid, load_skill())
        except Exception:           # skill eklenemese de ajan oluşturma engellenmez
            log.exception("claude-code skill'i eklenemedi")
            return
        done.setdefault(SEED_ID, []).append(uid)
        tmp = seed_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(done), encoding="utf-8")
        os.chmod(tmp, 0o600)
        os.replace(tmp, seed_file)

    ctx.on("agent/created", seed_skill)

