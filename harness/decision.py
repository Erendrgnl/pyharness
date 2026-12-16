"""Karar modelleri: hızlı, yapılandırılmış, olasılıklı kararlar (eklenti değil; kütüphane + model yönetimi).

"Karar" bir sohbet yanıtı değildir: bir durum metni (ya da JSON) ve önceden tanımlı sorular girer; her soru için tip güvenli
bir cevap ve olasılıklar çıkar. Metin ayrıştırma, şema hatası ya da serbest metin riski yoktur.

Soru türleri
    predicate : evet/hayır, ``p_true`` olasılığı
    choice    : adlandırılmış seçeneklerden biri; her seçenek için olasılık ve bir güven değeri
    score     : sıralı düzeylerden (örn. 0-4) biri; düzey olasılıkları, olasılık ağırlıklı puan ve güven

Karar modelleri ``config.yaml``'da ``decision_models`` listesinde tutulur ve Model yönetimi sayfasından eklenir.
Protokoller
    systemone : TypeSafe "System One" (Jev). ``POST {base_url}{path}``; varsayılan OpenRouter: ``https://openrouter.ai/api/alpha/decisions``, model ``~typesafe/jev-latest``
    decisions : OpenAI tarzı ``/decisions`` (``answers`` listesi döner)

Model hata verirse sıradaki etkin ve hazır model denenir. Hepsi başarısız olursa ``on_fail="neutral"`` (varsayılan) eşit
olasılıklı, güveni 0 olan cevaplar döndürür. Sonuçlar kısa süre bellekte önbelleğe alınır.

Güvenlik: API anahtarı yalnızca ``config.yaml`` (0600) ya da ortam değişkeninde tutulur, arayüze geri verilmez. Durum metni
üçüncü tarafa gider; hassas veri göndermeden önce sağlayıcının gizlilik şartlarına bakın.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any, Literal

import httpx

from harness.settings import DecisionModelSettings

log = logging.getLogger("harness.decision")

DEFAULTS = {
    "systemone": {"base_url": "https://openrouter.ai/api/alpha", "path": "/decisions", "model": "~typesafe/jev-latest"},
    "decisions": {"base_url": "https://api.openai.com/v1", "path": "/decisions", "model": ""},
}
PROTOCOLS = tuple(DEFAULTS)
MAX_STATE_CHARS = 60_000
CACHE_TTL_S = 3600
CACHE_MAX = 2000


class DecideError(Exception):
    pass


# ------------------------------------------------------------------ sorular ve cevaplar
@dataclass
class Question:
    name: str
    kind: Literal["predicate", "choice", "score"]
    instructions: str
    choices: dict[str, str | None] = field(default_factory=dict)          # choice: anahtar → açıklama
    levels: list[tuple[str, str | None]] = field(default_factory=list)    # score: (etiket, açıklama)
    true_means: str | None = None                                         # predicate
    false_means: str | None = None

    def canonical(self) -> dict[str, Any]:
        return {"n": self.name, "k": self.kind, "i": self.instructions, "c": self.choices, "l": self.levels,
                "t": self.true_means, "f": self.false_means}


def predicate(name_: str, instructions: str, *, true: str | None = None, false: str | None = None) -> Question:
    return Question(name_, "predicate", instructions, true_means=true, false_means=false)


def choice(name_: str, instructions: str, choices: dict[str, str | None] | list[str]) -> Question:
    opts = dict(choices) if isinstance(choices, dict) else {c: None for c in choices}
    if len(opts) < 2:
        raise ValueError("choice sorusunda en az iki seçenek olmalı")
    return Question(name_, "choice", instructions, choices=opts)


def score(name_: str, instructions: str, levels: list[str] | list[tuple[str, str | None]]) -> Question:
    lv = [(x, None) if isinstance(x, str) else (x[0], x[1]) for x in levels]
    if len(lv) < 2:
        raise ValueError("score sorusunda en az iki düzey olmalı")
    return Question(name_, "score", instructions, levels=lv)


@dataclass
class Answer:
    name: str
    kind: str
    probabilities: dict[str, float] = field(default_factory=dict)   # predicate: {"true","false"}; choice: anahtar; score: düzey etiketi
    value: Any = None                    # predicate: bool; choice: anahtar; score: olasılık ağırlıklı puan (0 tabanlı düzey)
    confidence: float | None = None
    calibrated: bool = False
    error: str | None = None

    @property
    def p_true(self) -> float:
        return self.probabilities.get("true", 0.0)

    def to_dict(self) -> dict[str, Any]:
        return {"name": self.name, "kind": self.kind, "probabilities": self.probabilities, "value": self.value,
                "confidence": self.confidence, "calibrated": self.calibrated, "error": self.error}


@dataclass
class Decision:
    answers: dict[str, Answer]
    provider: str = ""
    model: str = ""
    latency_ms: float = 0.0
    cached: bool = False
    fallback_from: list[str] = field(default_factory=list)   # başarısız olan sağlayıcılar
    usage: dict[str, Any] = field(default_factory=dict)
    failed: bool = False                                     # hiçbir sağlayıcı yanıt vermedi (neutral cevaplar)

    def __getitem__(self, key: str) -> Answer:
        return self.answers[key]

    def to_dict(self) -> dict[str, Any]:
        return {"answers": {k: a.to_dict() for k, a in self.answers.items()}, "provider": self.provider, "model": self.model,
                "latency_ms": round(self.latency_ms, 1), "cached": self.cached, "fallback_from": self.fallback_from,
                "usage": self.usage, "failed": self.failed}


def _clamp(p: Any) -> float:
    try:
        v = float(p)
    except (TypeError, ValueError):
        raise DecideError(f"olasılık sayı değil: {p!r}") from None
    if math.isnan(v):
        raise DecideError("olasılık NaN")
    return min(1.0, max(0.0, v))


def _weight(v: Any) -> float:
    """Model beyanı ağırlık: negatif olamaz; toplamı 1 yapmak _normalize'ın işi (6, 3, 1 → 0,6 / 0,3 / 0,1)."""
    try:
        w = float(v)
    except (TypeError, ValueError):
        raise DecideError(f"olasılık sayı değil: {v!r}") from None
    if math.isnan(w) or math.isinf(w):
        raise DecideError("olasılık sayı değil")
    return max(0.0, w)


def _normalize(probs: dict[str, float]) -> dict[str, float]:
    total = sum(probs.values())
    if total <= 0:
        return {k: 1.0 / len(probs) for k in probs} if probs else {}
    return {k: v / total for k, v in probs.items()}


def neutral(q: Question, error: str) -> Answer:
    if q.kind == "predicate":
        return Answer(q.name, q.kind, {"true": 0.5, "false": 0.5}, None, 0.0, False, error)
    if q.kind == "choice":
        n = len(q.choices)
        return Answer(q.name, q.kind, {k: 1 / n for k in q.choices}, None, 0.0, False, error)
    n = len(q.levels)
    return Answer(q.name, q.kind, {lbl: 1 / n for lbl, _ in q.levels}, None, 0.0, False, error)


def _score_value(q: Question, probs: dict[str, float]) -> float:
    return sum(i * probs.get(lbl, 0.0) for i, (lbl, _) in enumerate(q.levels))


# ------------------------------------------------------------------ yapılandırma


class Provider:
    calibrated = False

    def __init__(self, cfg: DecisionModelSettings, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.cfg = cfg
        self.snap = cfg.model_dump()          # reload() değişikliği buradan anlar (cfg yerinde değiştirilmiş olabilir)
        self.transport = transport

    @property
    def ready(self) -> tuple[bool, str]:
        return True, ""

    async def decide(self, state: Any, questions: list[Question]) -> tuple[dict[str, Answer], dict[str, Any], str]:
        raise NotImplementedError

    async def close(self) -> None:
        return None


class HttpProvider(Provider):
    calibrated = True

    def __init__(self, cfg: DecisionModelSettings, transport: httpx.AsyncBaseTransport | None = None) -> None:
        super().__init__(cfg, transport)
        key, _ = cfg.key()
        headers = {"Content-Type": "application/json"}
        if key:
            headers["Authorization"] = f"Bearer {key}"
        self.client = httpx.AsyncClient(
            base_url=cfg.base_url.rstrip("/"), headers=headers, timeout=httpx.Timeout(cfg.timeout_s, connect=min(10.0, cfg.timeout_s)),
            transport=transport, trust_env=False)

    @property
    def ready(self) -> tuple[bool, str]:
        if not self.cfg.base_url:
            return False, "adres tanımlı değil"
        if not self.cfg.key()[0]:
            return False, "API anahtarı yok"
        return True, ""

    async def close(self) -> None:
        await self.client.aclose()

    async def _post(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        try:
            r = await self.client.post(path, json=body)
        except httpx.TimeoutException as exc:
            raise DecideError(f"zaman aşımı ({self.cfg.timeout_s:g} sn)") from exc
        except httpx.HTTPError as exc:
            raise DecideError(f"bağlantı hatası: {type(exc).__name__}") from exc
        if r.status_code in (401, 403):
            raise DecideError(f"yetki hatası (HTTP {r.status_code}): anahtarı kontrol edin")
        if r.status_code == 429:
            raise DecideError("hız sınırı (HTTP 429)")
        if r.status_code >= 400:
            raise DecideError(f"HTTP {r.status_code}: {r.text[:600]}")
        try:
            data = r.json()
        except ValueError:
            raise DecideError("yanıt JSON değil") from None
        if not isinstance(data, dict):
            raise DecideError("yanıt beklenen biçimde değil")
        return data


class SystemOneProvider(HttpProvider):
    """TypeSafe System One: ``{"model", "state", "questions": {ad: {...}}}`` → ``{"answers": {ad: {...}}}``."""

    @staticmethod
    def encode(q: Question) -> dict[str, Any]:
        if q.kind == "predicate":
            out: dict[str, Any] = {"type": "noul", "instructions": q.instructions}
            crit = {k: v for k, v in (("true", q.true_means), ("false", q.false_means)) if v}
            if crit:
                out["criteria"] = crit
            return out
        if q.kind == "score":
            return {"type": "score", "instructions": q.instructions,
                    "criteria": [lbl if not d else f"{lbl}: {d}" for lbl, d in q.levels]}
        return {"type": "choice", "instructions": q.instructions, "criteria": dict(q.choices)}

    async def decide(self, state, questions):
        body = {"model": self.cfg.model, "state": state, "questions": {q.name: self.encode(q) for q in questions}}
        data = await self._post(self.cfg.path or "/decisions", body)
        raw = data.get("answers")
        if not isinstance(raw, dict):
            raise DecideError("yanıtta 'answers' yok")
        out: dict[str, Answer] = {}
        for q in questions:
            a = raw.get(q.name)
            if not isinstance(a, dict):
                raise DecideError(f"'{q.name}' sorusunun cevabı gelmedi")
            out[q.name] = self.decode(q, a)
        return out, _usage(data.get("usage")), str(data.get("model") or self.cfg.model)

    @staticmethod
    def decode(q: Question, a: dict[str, Any]) -> Answer:
        t = a.get("type")
        if t == "refusal":
            return neutral(q, f"model reddetti: {a.get('message') or ''}".strip())
        if q.kind == "predicate":
            if t != "noul":
                raise DecideError(f"'{q.name}': beklenmeyen cevap türü {t!r}")
            p = _clamp(a.get("noul"))
            return Answer(q.name, q.kind, {"true": p, "false": 1 - p}, p >= 0.5, max(p, 1 - p), True)
        if q.kind == "choice":
            if t != "choice":
                raise DecideError(f"'{q.name}': beklenmeyen cevap türü {t!r}")
            probs = {str(k): _clamp(v) for k, v in (a.get("probabilities") or {}).items()}
            pick = str(a.get("choice"))
            if pick not in q.choices:
                raise DecideError(f"'{q.name}': tanımsız seçenek {pick!r}")
            return Answer(q.name, q.kind, probs, pick, _clamp(a.get("confidence")), True)
        if t != "score":
            raise DecideError(f"'{q.name}': beklenmeyen cevap türü {t!r}")
        probs = {}
        for k, v in (a.get("probabilities") or {}).items():
            try:
                idx = int(k)
            except (TypeError, ValueError):
                raise DecideError(f"'{q.name}': düzey anahtarı sayı değil: {k!r}") from None
            if 0 <= idx < len(q.levels):
                probs[q.levels[idx][0]] = _clamp(v)
        value = a.get("score")
        return Answer(q.name, q.kind, probs, float(value) if isinstance(value, (int, float)) else _score_value(q, probs),
                      _clamp(a.get("confidence")), True)


class DecisionsProvider(HttpProvider):
    """OpenAI tarzı ``/decisions``: ``{"model","input","questions":[...]}`` → ``{"answers":[{type,name,...}]}``."""

    @staticmethod
    def encode(q: Question) -> dict[str, Any]:
        if q.kind == "predicate":
            meanings = [f"True means: {q.true_means}" if q.true_means else "", f"False means: {q.false_means}" if q.false_means else ""]
            extra = "\n".join(m for m in meanings if m)
            return {"name": q.name, "type": "predicate", "instructions": q.instructions + (f"\n\n{extra}" if extra else "")}
        if q.kind == "score":
            return {"name": q.name, "type": "score", "instructions": q.instructions,
                    "levels": [{"label": lbl, **({"description": d} if d else {})} for lbl, d in q.levels]}
        return {"name": q.name, "type": "choice", "instructions": q.instructions,
                "choices": [{"value": k, **({"description": d} if d else {})} for k, d in q.choices.items()]}

    async def decide(self, state, questions):
        content = [{"type": "input_json", "data": state} if isinstance(state, (dict, list)) else {"type": "input_text", "text": str(state)}]
        body = {"model": self.cfg.model, "input": [{"role": "user", "content": content}], "questions": [self.encode(q) for q in questions]}
        data = await self._post(self.cfg.path or "/decisions", body)
        raw = data.get("answers")
        if not isinstance(raw, list):
            raise DecideError("yanıtta 'answers' listesi yok")
        by_name = {a.get("name"): a for a in raw if isinstance(a, dict)}
        out: dict[str, Answer] = {}
        for q in questions:
            a = by_name.get(q.name)
            if a is None:
                raise DecideError(f"'{q.name}' sorusunun cevabı gelmedi")
            out[q.name] = self.decode(q, a)
        return out, _usage(data.get("usage")), str(data.get("model") or self.cfg.model)

    @staticmethod
    def decode(q: Question, a: dict[str, Any]) -> Answer:
        t = a.get("type")
        if t == "refusal":
            return neutral(q, f"model reddetti: {a.get('message') or ''}".strip())
        if t != q.kind:
            raise DecideError(f"'{q.name}': beklenmeyen cevap türü {t!r}")
        if q.kind == "predicate":
            p = _clamp(a.get("probability"))
            return Answer(q.name, q.kind, {"true": p, "false": 1 - p}, p >= 0.5, max(p, 1 - p), True)
        if q.kind == "choice":
            probs = {str(e.get("value")): _clamp(e.get("probability")) for e in a.get("probabilities") or [] if isinstance(e, dict)}
            pick = str(a.get("choice"))
            if pick not in q.choices:
                raise DecideError(f"'{q.name}': tanımsız seçenek {pick!r}")
            return Answer(q.name, q.kind, probs, pick, _clamp(a.get("confidence")), True)
        probs = {}
        for e in a.get("probabilities") or []:
            if isinstance(e, dict) and isinstance(e.get("value"), int) and 0 <= e["value"] < len(q.levels):
                probs[q.levels[e["value"]][0]] = _clamp(e.get("probability"))
        value = a.get("score")
        return Answer(q.name, q.kind, probs, float(value) if isinstance(value, (int, float)) else _score_value(q, probs),
                      _clamp(a.get("confidence")), True)



def _usage(u: Any) -> dict[str, Any]:
    if not isinstance(u, dict):
        return {}
    return {k: u.get(k) for k in ("input_tokens", "output_tokens", "cost", "total_tokens") if u.get(k) is not None}



PROVIDER_CLASSES = {"systemone": SystemOneProvider, "decisions": DecisionsProvider}


# ------------------------------------------------------------------ servis
class Stats:
    def __init__(self) -> None:
        self.calls = self.errors = self.cache_hits = 0
        self.latency_ms = 0.0
        self.input_tokens = self.output_tokens = 0
        self.cost = 0.0
        self.last_error: str | None = None
        self.last_used: float | None = None

    def to_dict(self) -> dict[str, Any]:
        ok = self.calls - self.errors
        return {"calls": self.calls, "errors": self.errors, "cache_hits": self.cache_hits,
                "avg_latency_ms": round(self.latency_ms / ok, 1) if ok > 0 else None,
                "input_tokens": self.input_tokens, "output_tokens": self.output_tokens, "cost": round(self.cost, 6),
                "last_error": self.last_error, "last_used": self.last_used}


class DecisionService:
    """``ctx.decide``. Modeller ``settings.decision_models`` listesinden okunur; ``reload()`` ile yeniden kurulur."""

    def __init__(self, settings, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.settings = settings
        self.transport = transport
        self.providers: dict[str, Provider] = {}
        self.stats: dict[str, Stats] = {}
        self.sem = asyncio.Semaphore(8)
        self._cache: OrderedDict[str, tuple[float, Decision]] = OrderedDict()
        self._retired: list[Provider] = []
        self.reload()

    @property
    def models(self) -> list[DecisionModelSettings]:
        return self.settings.decision_models

    def reload(self) -> None:
        new: dict[str, Provider] = {}
        for m in self.models:
            old = self.providers.get(m.id)
            new[m.id] = old if old is not None and old.snap == m.model_dump() else PROVIDER_CLASSES[m.protocol](m, self.transport)
            self.stats.setdefault(m.id, Stats())
        self._retired.extend(p for pid, p in self.providers.items() if new.get(pid) is not p)
        self.providers = new
        self._cache.clear()

    def default_id(self) -> str | None:
        d = self.settings.decision_default
        return d if d in self.providers else None

    def chain(self, model: str | None = None) -> list[str]:
        def usable(pid: str) -> bool:
            p = self.providers.get(pid)
            return p is not None and p.cfg.enabled and p.ready[0]

        first = model or self.default_id()
        order = ([first] if first else []) + [m.id for m in self.models if m.id != first]
        return [pid for pid in order if usable(pid)]

    async def ask(self, state: Any, questions: list[Question], *, model: str | None = None, purpose: str = "",
                  cache: bool = True, on_fail: Literal["neutral", "raise"] = "neutral") -> Decision:
        if not questions:
            raise ValueError("en az bir soru gerekli")
        names = [q.name for q in questions]
        if len(set(names)) != len(names):
            raise ValueError("soru adları benzersiz olmalı")
        if model and model not in self.providers:
            raise ValueError(f"karar modeli bulunamadı: {model}")
        if isinstance(state, str) and len(state) > MAX_STATE_CHARS:
            state = state[:MAX_STATE_CHARS]
        chain = self.chain(model)
        key = None
        if cache and chain:
            key = self._key(state, questions, chain[0])
            hit = self._cache_get(key)
            if hit is not None:
                self.stats.setdefault(hit.provider, Stats()).cache_hits += 1
                return hit
        failed: list[str] = []
        errors: dict[str, str] = {}
        for pid in chain:
            prov = self.providers[pid]
            st = self.stats.setdefault(pid, Stats())
            t0 = time.perf_counter()
            st.calls += 1
            st.last_used = time.time()
            try:
                async with self.sem:
                    answers, usage, mname = await prov.decide(state, questions)
            except (DecideError, asyncio.TimeoutError, Exception) as exc:   # noqa: BLE001 - bir model çökerse sıradakine geç
                msg = f"zaman aşımı ({prov.cfg.timeout_s:g} sn)" if isinstance(exc, asyncio.TimeoutError) else str(exc) or type(exc).__name__
                st.errors += 1
                st.last_error = msg
                failed.append(pid)
                errors[pid] = msg
                log.warning("karar modeli %s başarısız: %s", pid, msg)
                continue
            dt = (time.perf_counter() - t0) * 1000
            st.latency_ms += dt
            st.input_tokens += int(usage.get("input_tokens") or 0)
            st.output_tokens += int(usage.get("output_tokens") or 0)
            st.cost += float(usage.get("cost") or 0)
            result = Decision(answers, pid, mname, dt, False, failed, usage)
            if key is not None and not any(a.error for a in answers.values()):
                self._cache_put(key, result)
            return result
        if on_fail == "raise":
            raise DecideError("hiçbir karar modeli yanıt vermedi: " + ("; ".join(f"{k}: {v}" for k, v in errors.items()) or "etkin ve hazır karar modeli yok"))
        msg = "etkin karar modeli yok" if not chain else "hiçbir model yanıt vermedi"
        return Decision({q.name: neutral(q, msg) for q in questions}, "", "", 0.0, False, failed, {}, True)

    async def ask_one(self, state: Any, question: Question, **kw: Any) -> Answer:
        return (await self.ask(state, [question], **kw)).answers[question.name]

    async def test(self, model_id: str) -> dict[str, Any]:
        """Örnek bir kararı yalnızca bu modelle (yedeksiz, önbelleksiz) çalıştırır."""
        prov = self.providers.get(model_id)
        if prov is None:
            raise ValueError(f"karar modeli bulunamadı: {model_id}")
        ok, why = prov.ready
        if not ok:
            return {"ok": False, "error": why}
        qs = sample_questions()
        st = self.stats.setdefault(model_id, Stats())
        t0 = time.perf_counter()
        st.calls += 1
        st.last_used = time.time()
        try:
            answers, usage, mname = await prov.decide(SAMPLE_STATE, qs)
        except Exception as exc:  # noqa: BLE001
            msg = f"zaman aşımı ({prov.cfg.timeout_s:g} sn)" if isinstance(exc, asyncio.TimeoutError) else (str(exc) or type(exc).__name__)
            st.errors += 1
            st.last_error = msg
            return {"ok": False, "error": msg}
        dt = (time.perf_counter() - t0) * 1000
        st.latency_ms += dt
        st.input_tokens += int(usage.get("input_tokens") or 0)
        st.output_tokens += int(usage.get("output_tokens") or 0)
        st.cost += float(usage.get("cost") or 0)
        return {"ok": True, "latency_ms": round(dt, 1), "model": mname, "usage": usage, "calibrated": prov.calibrated, "state": SAMPLE_STATE,
                "questions": [{"name": q.name, "kind": q.kind, "instructions": q.instructions,
                               "options": list(q.choices) or [lbl for lbl, _ in q.levels]} for q in qs],
                "answers": {k: a.to_dict() for k, a in answers.items()}}

    # ---- önbellek (bellekte)
    def _key(self, state: Any, questions: list[Question], first: str) -> str:
        p = self.providers[first]
        blob = json.dumps({"s": state, "q": [q.canonical() for q in questions], "p": first, "m": p.cfg.model, "t": p.cfg.protocol},
                          ensure_ascii=False, sort_keys=True, default=str)
        return hashlib.sha256(blob.encode()).hexdigest()

    def _cache_get(self, key: str) -> Decision | None:
        hit = self._cache.get(key)
        if hit is None or time.time() - hit[0] > CACHE_TTL_S:
            self._cache.pop(key, None)
            return None
        d = hit[1]
        return Decision(d.answers, d.provider, d.model, 0.0, True, [], d.usage)

    def _cache_put(self, key: str, result: Decision) -> None:
        self._cache[key] = (time.time(), result)
        while len(self._cache) > CACHE_MAX:
            self._cache.popitem(last=False)

    def clear_cache(self) -> int:
        n = len(self._cache)
        self._cache.clear()
        return n

    async def close(self) -> None:
        for p in [*self.providers.values(), *self._retired]:
            await p.close()


SAMPLE_STATE = ("Müşteri mesajı: \"Siparişim üç gündür gelmedi ve kimse dönüş yapmadı. Çok sinirliyim, iptal etmeyi düşünüyorum.\" "
                "Sipariş: 12 kalem, 3 defter. Müşteri 4 yıldır alışveriş yapıyor.")


def sample_questions() -> list[Question]:
    # Yalnızca "choice": OpenRouter'daki Jev ucunda doğrulanmış tek soru türü (futsim bununla çalışıyor).
    # predicate/score desteği modele göre değişebilir; gerçek kullanımda denenmeli.
    return [choice("duygu", "Müşterinin duygusu nedir?", {"olumlu": "memnun", "olumsuz": "kızgın ya da üzgün", "notr": "tarafsız"})]
