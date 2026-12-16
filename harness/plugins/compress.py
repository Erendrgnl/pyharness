"""Otomatik bağlam sıkıştırma (ctx.compress): sohbet geçmişi modelin bağlamına yaklaşınca eski kısmı LLM özetler.

Ayarlar (``config.yaml``): ``llm.providers[].context_windows`` (model → token) ve ``agent.auto_compress``
(true/false), ``compress_at`` (varsayılan 0.9), ``keep_recent_turns`` (varsayılan 3), ``compress_model``.

Nasıl çalışır:

- Her model çağrısından önce (``agent/pre-request``) tahmini bağlam boyutu ölçülür: son yanıtın
  ``usage.prompt_tokens`` değeri + sonradan eklenenler (karakter/3). Sıkıştırma sonrası ilk adımda kesin değer
  olmadığından tüm mesajlar karakter/3 ile tahmin edilir (bilerek biraz yüksek: erken sıkıştırmak güvenlidir).
  Pencere tanımsızsa eşik denetimi yapılmaz.
- Eşik (``compress_at`` × pencere) aşılırsa son ``keep_recent_turns`` tur aynen kalır, ondan öncesini model
  özetler. Neyin önemli olduğuna model karar verir; özet kullanıcı talimatlarını, kararları, dosya yollarını,
  mevcut durumu, hataları ve bekleyen işleri korur. Önceki özet varsa yeni parçayla birleştirilir (özet büyümez).
- Model "bağlam çok uzun" hatası verirse (``agent/llm-error``) pencere tanımlı olmasa da bir kez sıkıştırıp
  aynı adımı yeniden dener.
- Günlük hiç silinmez: ``context/compress`` olayı özeti ve ``upto`` (ilk aynen kalan olay indisi) taşır;
  yalnızca modele giden görünüm (``Session.derive_messages``) değişir. Sohbet ekranı geçmişi aynen gösterir,
  yalnızca "Bağlam sıkıştırıldı" satırı eklenir (özet metni arayüze gönderilmez).
- Kesim noktaları güvenlidir (tur başı ya da asistan mesajı önü): araç çağrısı ile sonucu ayrılmaz.
  Son turlar özetlenecek bir şey bırakmazsa (tek turda şişen araç döngüsü) acil durumda mevcut turun eski
  adımlarının yarısı özetlenir.
- Özet çağrısı başarısız olursa kullanıcı bloklanmaz: hata loglanır ve bir süre yeniden denenmez.
"""
from __future__ import annotations

import json
import logging
from typing import Any

from harness.plugins.llm import LLMError
from harness.plugins.sessions import SUMMARY_PREFIX

name = "compress"
inject = ("agents", "sessions", "llm")
log = logging.getLogger("harness.compress")

CHARS_PER_TOKEN = 3
RESULT_HEAD, RESULT_TAIL = 2500, 1500          # özetleyiciye giden tek araç sonucunun sınırı
CALL_ARGS_MAX = 600
SUMMARY_MAX_CHARS = 24_000
FALLBACK_BUDGET_CHARS = 120_000                # pencere bilinmiyorsa bir özet çağrısına girecek en çok metin
RETRY_AFTER_EVENTS = 8                         # başarısız/yetersiz sıkıştırmadan sonra tekrar denemeden önce
CONTEXT_ERRORS = ("context_length", "context length", "maximum context", "context window", "too many tokens",
                  "reduce the length", "prompt is too long", "input is too long", "exceeds the model")

SYSTEM = (
    "Sen bir bağlam sıkıştırıcısın. Bir yazılım ajanı ile kullanıcı arasındaki konuşmanın eski bölümü verilecek. "
    "Ajan, bu bölümü silinmiş olarak yalnızca senin özetinle çalışmaya devam edecek; bu yüzden neyin önemli olduğuna "
    "sen karar ver.\n\n"
    "Mutlaka koru: kullanıcının talimat ve tercihleri (mümkünse kullanıcının kendi sözleriyle), alınan kararlar ve "
    "nedenleri, oluşturulan/değiştirilen/okunan dosya yolları, mevcut durum, bekleyen işler ve sıradaki adım, "
    "karşılaşılan hatalar ve nasıl çözüldükleri ya da çözülmediği, çözülmemiş sorular, önemli sabitler (yol, ad, "
    "komut, sayı, kimlik).\n"
    "Atla: tekrarlar, selamlaşma, başarısız denemelerin ayrıntısı, uzun ham çıktılar (gerekirse tek cümleyle "
    "sonucunu yaz). Araçla yeniden okunabilecek içeriği kopyalama; yalnızca nerede olduğunu yaz.\n\n"
    "Girdide '## Önceki özet' varsa onu ve yeni konuşma bölümünü BİRLEŞTİREREK tek, güncel bir özet üret. "
    "Yalnızca özeti yaz (başlıklı, madde madde Markdown; en çok yaklaşık 1500 kelime), Türkçe."
)


def estimate_tokens(agent) -> int:
    """Bir sonraki model isteğinin tahmini token sayısı."""
    events = agent.session.events
    last_a = next((i for i in range(len(events) - 1, -1, -1) if events[i]["type"] == "assistant/message"), None)
    last_c = next((i for i in range(len(events) - 1, -1, -1) if events[i]["type"] == "context/compress"), None)
    usage = (events[last_a]["data"].get("usage") or {}) if last_a is not None else {}
    if last_a is not None and usage.get("prompt_tokens") and (last_c is None or last_c < last_a):
        added = sum(len(str(e["data"].get("content") or "")) for e in events[last_a + 1:]
                    if e["type"] in ("tool/result", "user/message"))
        return int(usage["prompt_tokens"]) + int(usage.get("completion_tokens") or 0) + added // CHARS_PER_TOKEN
    msgs = agent.session.derive_messages()
    chars = len(json.dumps(msgs, ensure_ascii=False)) + len(json.dumps(agent.ctx.tools.schemas(agent), ensure_ascii=False))
    return chars // CHARS_PER_TOKEN


def choose_cut(events: list[dict[str, Any]], start: int, keep_turns: int) -> int | None:
    """İlk aynen kalacak olay indisi; özetlenecek bir şey yoksa None. Kesim noktaları güvenlidir."""
    def has_content(a: int, b: int) -> bool:
        return any(e["type"] in ("user/message", "assistant/message", "tool/result") for e in events[a:b])

    turns = [i for i, e in enumerate(events) if e["type"] == "turn/start" and i >= start]
    if len(turns) > keep_turns and has_content(start, turns[-keep_turns]):
        return turns[-keep_turns]
    steps = [i for i, e in enumerate(events) if e["type"] == "assistant/message" and i >= start]
    if len(steps) >= 4:                                   # acil durum: mevcut turun eski adımlarının yarısı
        cut = steps[len(steps) // 2]
        return cut if has_content(start, cut) else None
    return None


def render(msgs: list[dict[str, Any]], names: dict[str, str]) -> list[str]:
    """Mesajları özetleyiciye gidecek metin parçalarına çevirir; uzun araç sonuçlarını baş+son bırakarak kısaltır."""
    out: list[str] = []
    for m in msgs:
        role = m["role"]
        if role == "user":
            out.append(f"KULLANICI: {m['content']}")
        elif role == "assistant":
            parts = [f"ASİSTAN: {m.get('content') or ''}".rstrip()]
            for c in m.get("tool_calls") or []:
                fn = c["function"]
                names[c["id"]] = fn["name"]
                parts.append(f"  ↳ araç çağrısı: {fn['name']}({(fn.get('arguments') or '')[:CALL_ARGS_MAX]})")
            out.append("\n".join(parts))
        elif role == "tool":
            body = str(m.get("content") or "")
            if len(body) > RESULT_HEAD + RESULT_TAIL:
                body = (f"{body[:RESULT_HEAD]}\n[... {len(body) - RESULT_HEAD - RESULT_TAIL} karakter atlandı ...]\n"
                        f"{body[-RESULT_TAIL:]}")
            out.append(f"ARAÇ SONUCU ({names.get(m.get('tool_call_id'), '?')}): {body}")
    return out


def chunks_of(items: list[str], budget: int) -> list[list[str]]:
    chunks: list[list[str]] = [[]]
    size = 0
    for it in items:
        if chunks[-1] and size + len(it) > budget:
            chunks.append([])
            size = 0
        chunks[-1].append(it)
        size += len(it)
    return chunks


def is_context_error(exc: LLMError) -> bool:
    msg = str(exc).lower()
    return exc.status in (400, 413) and any(k in msg for k in CONTEXT_ERRORS)


class Compressor:
    def __init__(self, ctx) -> None:
        self.ctx = ctx
        self.blocked: dict[str, int] = {}        # oturum → bu olay sayısına kadar tekrar deneme

    @property
    def cfg(self):
        return self.ctx.settings.agent

    async def summarize(self, agent, prev: str | None, msgs: list[dict[str, Any]], window: int | None) -> tuple[str, int]:
        budget = int(window * 0.5 * CHARS_PER_TOKEN) if window else FALLBACK_BUDGET_CHARS
        items = render(msgs, {})
        summary, passes = prev or "", 0
        for chunk in chunks_of(items, max(budget, 8000)):
            user = f"## Önceki özet\n{summary or '(yok)'}\n\n## Özetlenecek yeni konuşma bölümü\n" + "\n\n".join(chunk)
            res = await self.ctx.llm.complete(self.cfg.compress_model or agent.model,
                                              [{"role": "system", "content": SYSTEM}, {"role": "user", "content": user}])
            text = (res.content or "").strip()
            if not text:
                raise LLMError("özetleyici boş yanıt verdi")
            summary, passes = text[:SUMMARY_MAX_CHARS], passes + 1
        return summary, passes

    async def compress(self, agent, *, reason: str, window: int | None = None) -> bool:
        session = agent.session
        events = session.events
        last_c = next((i for i in range(len(events) - 1, -1, -1) if events[i]["type"] == "context/compress"), None)
        prev = events[last_c]["data"] if last_c is not None else None
        start = prev["upto"] if prev else 0
        cut = choose_cut(events, start, self.cfg.keep_recent_turns)
        if cut is None:
            return False
        before = estimate_tokens(agent)
        old = session.messages_of(events[start:cut])
        summary, passes = await self.summarize(agent, prev["summary"] if prev else None, old, window)
        tail = session.messages_of(events[cut:])
        chars = (len(SUMMARY_PREFIX) + len(summary) + len(json.dumps(tail, ensure_ascii=False))
                 + len(json.dumps(agent.ctx.tools.schemas(agent), ensure_ascii=False))
                 + len(next((e["data"].get("content") or "" for e in reversed(events) if e["type"] == "system/message"), "")))
        after = chars // CHARS_PER_TOKEN
        await self.ctx.sessions.append(session, "context/compress", {
            "summary": summary, "upto": cut, "summarized_events": cut - start, "kept_turns": self.cfg.keep_recent_turns,
            "tokens_before": before, "tokens_after": after, "model": self.cfg.compress_model or agent.model,
            "passes": passes, "reason": reason})
        log.info("oturum %s sıkıştırıldı (%s): ~%d → ~%d token, %d olay özetlendi", session.id, reason, before, after,
                 cut - start)
        if after >= before * 0.95:                   # kazanç yok: hemen tekrar deneme
            self.blocked[session.id] = len(session.events) + RETRY_AFTER_EVENTS
        return True

    async def guarded(self, agent, *, reason: str, window: int | None = None) -> bool:
        if self.blocked.get(agent.id, 0) > len(agent.session.events):
            return False
        try:
            return await self.compress(agent, reason=reason, window=window)
        except Exception as exc:                      # CancelledError BaseException'dır, buradan geçmez
            log.warning("bağlam sıkıştırılamadı (oturum %s): %r", agent.id, exc)
            self.blocked[agent.id] = len(agent.session.events) + RETRY_AFTER_EVENTS
            return False


async def apply(ctx, config) -> None:
    svc = Compressor(ctx)
    await ctx.provide("compress", svc)

    async def on_pre(agent) -> None:
        cfg = ctx.settings.agent
        if not cfg.auto_compress:
            return
        window = ctx.llm.context_window(agent.model)
        if window and estimate_tokens(agent) >= cfg.compress_at * window:
            await svc.guarded(agent, reason="eşik", window=window)

    async def on_error(agent, exc) -> dict[str, Any] | None:
        if ctx.settings.agent.auto_compress and isinstance(exc, LLMError) and is_context_error(exc):
            if await svc.guarded(agent, reason="hata", window=ctx.llm.context_window(agent.model)):
                return {"retry": True}
        return None

    ctx.on("agent/pre-request", on_pre)
    ctx.on("agent/llm-error", on_error)
    ctx.on("session/deleted", lambda sid: svc.blocked.pop(sid, None))
