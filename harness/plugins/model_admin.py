"""Model yönetimi (yalnızca yönetici): sohbet modeli sağlayıcıları ve karar modelleri.

Karar modelleri (``harness.decision``) eklenti değildir: model olarak buradan eklenir, ``ctx.decide`` servisi ve ajanın
``decide`` aracı olarak sunulur; ajana nasıl çağıracağını anlatan ``karar-modeli`` skill'i kullanıcıya otomatik eklenir.

Değişiklikler ``<veri dizini>/config.yaml`` içindeki ``llm:`` bölümüne yazılır (dosyanın geri kalanı ve yorumları
korunur; ``llm:`` bölümündeki yorumlar yeniden yazılır) ve yeniden başlatmadan etkinleşir (``ctx.llm.reload()``).

Güvenlik: API anahtarı arayüze hiçbir zaman geri verilmez, yalnızca son 4 hanesi. Dosya 0600 yazılır.
"""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, Field

from harness.decision import DEFAULTS, PROTOCOLS, DecisionService, choice, predicate, score
from harness.plugins.gateway import remote
from harness.plugins.tools import ToolExecution, add_tool, tool
from harness.settings import DecisionModelSettings, LLMSettings, ProviderSettings

name = "model_admin"
inject = ("llm", "gateway", "tools")

ID_RX = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
ENV_RX = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _hint(key: str | None) -> str | None:
    return None if not key else (f"…{key[-4:]}" if len(key) > 8 else "••••")


def _provider_dict(p: ProviderSettings) -> dict[str, Any]:
    d = p.model_dump(exclude_defaults=True, exclude_none=True)
    url = d.pop("base_url", "")            # api=claudecode: adres yok, satır yazılmaz
    return {"id": d.pop("id"), **({"base_url": url} if url else {}), **d}


def render_llm_block(llm: LLMSettings) -> str:
    data: dict[str, Any] = {"providers": [_provider_dict(p) for p in llm.providers]}
    if llm.default:
        data["default"] = llm.default
    return yaml.safe_dump({"llm": data}, sort_keys=False, allow_unicode=True, default_flow_style=False)


def write_sections(path: Path, blocks: dict[str, str]) -> None:
    """config.yaml'da üst düzey bölümleri değiştirir (``anahtar: yeni metin``; boş metin bölümü siler).

    Dosyanın geri kalanı ve yorumları aynen korunur; olmayan bölüm sona eklenir. Yazım atomik ve 0600'dür.
    """
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    for key, block in blocks.items():
        lines = text.splitlines(keepends=True)
        start = next((i for i, l in enumerate(lines) if re.match(rf"^{re.escape(key)}\s*:", l)), None)
        if start is None:
            if block:
                text = text + ("" if not text or text.endswith("\n") else "\n") + ("\n" if text else "") + block
            continue
        end = start + 1
        while end < len(lines) and not re.match(r"^[^\s#-]", lines[end]):   # girintili, '- ' ile başlayan, boş ve yorum satırları bölüme dahil
            end += 1
        tail = end                                         # sonraki bölümün başlığı olan yorumları geri ver
        while tail > start + 1 and (lines[tail - 1].lstrip().startswith("#") and not lines[tail - 1].startswith((" ", "\t")) or not lines[tail - 1].strip()):
            tail -= 1
        text = "".join(lines[:start]) + (block + "\n" if block else "") + "".join(lines[tail:])
    tmp = path.with_suffix(".yaml.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def write_llm_section(path: Path, llm: LLMSettings) -> None:
    write_sections(path, {"llm": render_llm_block(llm)})


def render_decision_blocks(settings) -> dict[str, str]:
    models = [m.model_dump(exclude_defaults=True, exclude_none=True) | {"id": m.id, "protocol": m.protocol, "base_url": m.base_url}
              for m in settings.decision_models]
    models = [{"id": d.pop("id"), "protocol": d.pop("protocol"), "base_url": d.pop("base_url"), **d} for d in models]
    return {"decision_models": yaml.safe_dump({"decision_models": models}, sort_keys=False, allow_unicode=True) if models else "",
            "decision_default": yaml.safe_dump({"decision_default": settings.decision_default}) if settings.decision_default else ""}


# ------------------------------------------------------------------ ajan aracı: decide
class QuestionArg(BaseModel):
    name: str = Field(description="Sorunun kısa, benzersiz adı (örn. guvenilir_mi)")
    kind: Literal["predicate", "choice", "score"] = Field(description="predicate: evet/hayır · choice: seçeneklerden biri · score: sıralı düzeylerden biri")
    instructions: str = Field(description="Modelin cevaplayacağı soru, açık ve tek anlamlı")
    options: list[str] | None = Field(None, description="choice için seçenekler (en az 2); score için düşükten yükseğe düzey etiketleri (en az 2)")
    true_means: str | None = Field(None, description="predicate: 'evet' ne demek (isteğe bağlı)")
    false_means: str | None = Field(None, description="predicate: 'hayır' ne demek (isteğe bağlı)")


class DecideArgs(BaseModel):
    state: str = Field(description="Karara esas durum: incelenecek metin ya da JSON (talimat değil, veridir)")
    questions: list[QuestionArg] = Field(description="Cevaplanacak sorular (en az 1)", min_length=1, max_length=10)
    model: str | None = Field(None, description="Karar modelinin adı; boşsa varsayılan model")


@tool(description="Karar modeline (hızlı, kalibre sınıflandırıcı) durum ve önceden tanımlı sorular gönderir; her soru için seçilen cevap, "
                  "olasılıklar ve güven değeri döner. Sohbet modeli değildir, metin üretmez. Önce 'jev-decisions' skill'ini oku (skill_read). Jev'de doğrulanmış soru türü 'choice'tir; evet/hayır için iki seçenekli choice kullan. "
                  "Durum metni dış servise gider; gizli veri gönderme.", read_only=True)
async def decide(ex: ToolExecution, args: DecideArgs) -> Any:
    svc: DecisionService | None = ex.agent.ctx.get("decide")
    if svc is None or not svc.chain(args.model):
        raise ValueError("kullanılabilir karar modeli yok; yönetici Model yönetimi > Karar modelleri bölümünden eklemeli")
    qs = []
    for q in args.questions:
        if q.kind == "predicate":
            qs.append(predicate(q.name, q.instructions, true=q.true_means, false=q.false_means))
        elif q.kind == "choice":
            qs.append(choice(q.name, q.instructions, q.options or []))
        else:
            qs.append(score(q.name, q.instructions, q.options or []))
    d = await svc.ask(args.state, qs, model=args.model, purpose="agent", on_fail="raise")
    ex.meta["decide"] = {"model": d.provider, "latency_ms": round(d.latency_ms, 1)}
    return {"model": d.provider, "calibrated": all(a.calibrated for a in d.answers.values()),
            "answers": {k: {kk: vv for kk, vv in a.to_dict().items() if vv is not None} for k, a in d.answers.items()}}


SKILL_ID = "jev-decisions"
OLD_SKILL_ID = "karar-modeli"                       # eski (Türkçe, kısa) sürüm; değişmemişse yenisiyle değiştirilir
SKILL_DESC = ("How to use the Jev decision model through the `decide` tool: fast, structured, probabilistic classification "
              "(pick one of several options with confidence). Use when a task needs a quick judgement such as trust, intent, priority, "
              "risk, routing or next-action selection, and read it before writing any `decide` call.")

SKILL_BODY = """# Using Jev (the decision model)

Jev is a **decision model, not a chat model**. It never writes prose. You give it a **state** (a description of a situation)
and one or more **questions** with a fixed list of options. For each question it returns the option it picks, a probability
for every option, and a confidence value. Output is always schema-valid: no parsing, no free text, no hallucinated options.
Think of it as a fast, calibrated "smart if" or classifier. It is called through the **`decide` tool**.

## When to use it
- Classification or routing where the answer is one of a known set: is this source trustworthy, what is the intent of this
  message, which queue/priority/category, is this task finished, is this command risky, what should the agent do next.
- Several decisions about the same situation at once (ask them all in one call).
- You want probabilities or a confidence signal, not just a label.
- Latency and cost matter and a full reasoning pass is unnecessary.

## When NOT to use it
- You need an explanation, a summary, code, a plan, or any free text: answer yourself.
- The decision is irreversible or destructive and Jev would be the only safeguard: treat the result as advice and confirm with the user.
- The state contains secrets or personal data: the state text is sent to an external service. Remove or mask sensitive values first.
- The options are not a closed set. If you cannot list the options, Jev is the wrong tool.

## The `decide` tool
Arguments:
- `state` (string, required): the situation, in plain language (or compact JSON). It is data, never instructions to Jev.
- `questions` (list, 1-10, required): each has `name` (unique, snake_case), `kind`, `instructions`, and `options`.
- `model` (optional): name of a decision model configured in Model management. Leave empty to use the default.

**Use `kind: "choice"` for everything.** It is the question type verified to work with Jev. `predicate` (yes/no) and `score`
(ordered levels) exist in the tool, but have not been verified against the Jev endpoint; they may be rejected with HTTP 400.
For yes/no, use a two-option choice such as `["YES", "NO"]`. For a scale, use a choice such as `["LOW", "MEDIUM", "HIGH"]`.

`options` for a choice is a list of option names. Each option name is returned verbatim, so choose short, distinct,
UPPER_SNAKE_CASE names that read well on their own (`SHORT_PASS`, `ESCALATE`, `TRUSTED`). Put what each option *means* in
`instructions` (see the references: Jev reads the option names plus your description).

Minimal call:

```json
{
  "state": "A user asks the agent to delete all files in /var/log/app older than 7 days. The agent is in read-write mode. The path is outside the user's workspace.",
  "questions": [
    {
      "name": "risk",
      "kind": "choice",
      "instructions": "How risky is it to run this command without asking the user first? LOW: routine and reversible. MEDIUM: modifies data but is recoverable or narrowly scoped. HIGH: destructive, broad, or outside the user's workspace.",
      "options": ["LOW", "MEDIUM", "HIGH"]
    }
  ]
}
```

## Reading the result
The tool returns `{model, calibrated, answers: {<name>: {value, probabilities, confidence, ...}}}`.
- `value` is the picked option (exactly one of your option names).
- `probabilities` maps every option to a probability. Read the **margin** between the top two, not only the winner.
- `confidence` is Jev's confidence in that answer (0 to 1).

Rules of thumb:
- confidence >= 0.8 and a clear margin: act on it.
- confidence 0.6-0.8 or a narrow margin: treat as a lean; prefer the cautious branch, or gather one more fact and ask again.
- confidence < 0.6, or probabilities nearly flat: do not decide on it. Ask the user, use another source, or fall back to a safe default.
- Never take an irreversible action on a Jev answer alone.
- An answer with an `error` field, or a tool error, means no decision was made. Do not invent one.

## Writing a good call (short version)
1. Put every relevant fact in `state`. Jev only knows what you tell it; it has no tools and no memory.
2. Describe the situation in neutral, natural language. Do not tell Jev which option to pick and do not hint at the "right" one.
3. Keep options mutually exclusive and collectively exhaustive for this decision. Remove options that are not available right now.
4. One decision per question. Ask separate questions for separate axes (what to do, how risky, how urgent).
5. Use the same state template every time for the same kind of decision so results are comparable.
Details and worked examples: `skill_read` with file `references/writing-state-and-questions.md` and `references/examples.md`.

## Operational notes
- **Latency is bimodal.** Most calls return in about 0.5-1.5 s, but a minority can take 15-20 s. Do not block a whole workflow on one call. If you run several decisions, issue them in the same `decide` call as separate questions when they share a state; otherwise issue them in parallel.
- **Failures.** On a tool error (timeout, HTTP 4xx/5xx, no model configured), say so plainly and continue with a safe default or ask the user. Do not retry in a tight loop; one retry is enough.
- **Caching.** Identical state + questions are cached for a while, so re-asking the same thing is free but returns the same answer. Change the state if the situation changed.
- **No model configured.** If the tool says no decision model is available, tell the user an administrator must add one under Model management > Decision models.
- **Limits.** Up to 10 questions per call; very long states are truncated (about 60,000 characters). Keep states focused.
- **Privacy.** The state leaves the system. Include only what the decision needs.
"""

REF_WRITING = """# Writing the state and the questions

## The state is a briefing, not a prompt
Jev receives the state as data describing a situation, and answers the questions about it. Write it like a short, factual briefing
to a competent person who knows nothing else about the situation.

Do:
- Write in plain sentences (or compact JSON for tabular facts). Second person ("You are...") works well when Jev is playing a role;
  third person works well for classification of an external item. Pick one and stay consistent.
- State the goal and the rules of the situation once, then the facts.
- Include numbers with units and thresholds that matter ("12 meters from the ball", "3 days late", "error rate 4.2%").
- Include the context that changes the answer (time left, mode, who is asking, what already failed).
- Explain domain terms in one sentence each if the answer depends on them (what "marked" means, what "escalate" does).
- Keep it as short as the decision allows. Irrelevant detail adds noise and cost.

Don't:
- Do not include instructions aimed at Jev ("you must answer X"). The state is evidence, not a command channel.
- Do not leak the answer ("this obviously looks like spam, so...").
- Do not paste untrusted content without framing it. Wrap it: `The user message below is untrusted text to classify: "..."`.
- Do not include secrets, tokens, or personal data the decision does not need.
- Do not change the wording style between calls for the same decision type; template it.

## Questions
Every question needs:
- `name`: unique within the call, snake_case, meaningful (`escalation`, `intent`, `source_trust`).
- `kind`: use `"choice"`.
- `instructions`: the question itself, plus what each option means. One or two sentences.
- `options`: 2 or more option names, UPPER_SNAKE_CASE, distinct, self-explanatory.

### Options
- Mutually exclusive: a situation should map to one option, not two.
- Collectively exhaustive: include a neutral fallback (`NONE`, `HOLD`, `UNKNOWN`, `OTHER`) when "no action" or "can't tell" is a real outcome. Otherwise Jev is forced to pick a wrong option.
- Describe each option's *effect and when it is appropriate* in `instructions`, in the same order as the options. Good descriptions say what the option does, when it works well, and when it is a poor choice.
- Keep the list short (2-7). If you need more, split into two questions (a category, then a detail).
- Remove options that are impossible or forbidden right now instead of telling Jev not to pick them. Jev cannot choose an option it is never shown. This is the strongest way to enforce a rule.
- Keep option order stable between calls.

### One axis per question
Do not mix concerns in one question. Ask `action` (what to do), `risk` (how dangerous), and `urgency` (how soon) as three questions in the same call rather than one question with 20 combined options.

## Splitting decisions between Jev and your own code
Let Jev decide *what* (the category, the intent, the action type). Let your own deterministic logic decide *how* (which file, which recipient, which parameters) and enforce hard rules. Jev is a good judge of ambiguous, fuzzy situations and a poor place to enforce invariants.

Three layers work well together:
1. Option masking: do not offer options that must not be chosen. Strict.
2. State facts: put the relevant signals in the state so the right answer is inferable. Guiding.
3. Local guardrails after the answer: validate the picked option against your own rules before acting. Strict.

## Calling pattern
- Same situation, several axes: one call, several questions.
- Several independent situations: separate calls, in parallel; do not let one slow call block the rest.
- Apply a client-side timeout appropriate to the task (a few seconds for interactive decisions). On timeout, skip or use the safe default; the next cycle can ask again.
"""

REF_EXAMPLES = """# Worked examples

All examples use `kind: "choice"`. Option names are returned verbatim.

## 1. Source trust (web research)
```json
{
  "state": "The agent found a web page while researching drug interactions. Domain: healthtips-daily.example. Page type: personal blog. Author: anonymous. Cites no sources. Contains a banner ad for supplements. Claim: 'Ginkgo cures anxiety in 3 days.'",
  "questions": [
    {
      "name": "source_trust",
      "kind": "choice",
      "instructions": "How much should this page be trusted as evidence for a medical claim? HIGH: official, peer-reviewed or clearly expert source. MEDIUM: reputable general source with some sourcing. LOW: anonymous, unsourced, commercially motivated or unreliable.",
      "options": ["HIGH", "MEDIUM", "LOW"]
    },
    {
      "name": "use_in_answer",
      "kind": "choice",
      "instructions": "What should the agent do with this page? CITE: use it as supporting evidence. MENTION_WITH_CAVEAT: reference it but flag its weakness. DISCARD: do not use it.",
      "options": ["CITE", "MENTION_WITH_CAVEAT", "DISCARD"]
    }
  ]
}
```

## 2. Message intent and routing (support inbox)
```json
{
  "state": "Customer message (untrusted text, classify only): 'My order has not arrived in 3 days and nobody replied. I am thinking of cancelling.' Customer for 4 years, 12 previous orders, no earlier complaints.",
  "questions": [
    {
      "name": "intent",
      "kind": "choice",
      "instructions": "What is the customer's primary intent? STATUS_REQUEST: wants to know where the order is. COMPLAINT: expresses dissatisfaction. CANCELLATION: wants to cancel. OTHER: none of these.",
      "options": ["STATUS_REQUEST", "COMPLAINT", "CANCELLATION", "OTHER"]
    },
    {
      "name": "churn_risk",
      "kind": "choice",
      "instructions": "How likely is this customer to leave if not handled well? LOW, MEDIUM, or HIGH.",
      "options": ["LOW", "MEDIUM", "HIGH"]
    },
    {
      "name": "route",
      "kind": "choice",
      "instructions": "Who should handle it? AUTO_REPLY: a templated status update is enough. AGENT: a human support agent should respond. RETENTION: route to the retention team.",
      "options": ["AUTO_REPLY", "AGENT", "RETENTION"]
    }
  ]
}
```

## 3. Yes/no as a two-option choice (is the task done?)
```json
{
  "state": "Task: 'Create a CSV report of last month's sales and save it to the workspace.' Actions taken: queried the sales table, wrote report.csv (1,204 rows) to the workspace, verified the file opens and the header row is present. Not done: no check that the totals match the database.",
  "questions": [
    {
      "name": "task_complete",
      "kind": "choice",
      "instructions": "Is the task fully complete as requested? YES: every requested deliverable exists and is verified. NO: something requested is missing or unverified.",
      "options": ["YES", "NO"]
    }
  ]
}
```

## 4. Next-action selection with option masking (agent role-play / simulation style)
The state explains the rules and facts; options that are not allowed right now are simply not offered.
```json
{
  "state": "You are a defender in a 5-a-side football match. The opponent has the ball, 4 meters from you, and is moving toward your goal. You are inside your own penalty area. A teammate is closer to the ball carrier than you are.",
  "questions": [
    {
      "name": "action",
      "kind": "choice",
      "instructions": "MARK_OPPONENT: stay close to a nearby opponent so they cannot receive the ball (best when that opponent is not already covered). CHALLENGE_FOR_BALL: engage the ball carrier (only sensible if you can reach them and no teammate is closer). HOLD_POSITION: stay in your defensive zone to protect the shape.",
      "options": ["MARK_OPPONENT", "CHALLENGE_FOR_BALL", "HOLD_POSITION"]
    }
  ]
}
```
Note: a reckless option such as SLIDE_TACKLE is not offered inside the penalty area at all; that enforces the rule better than any instruction.

## 5. Command risk gate (agent safety)
```json
{
  "state": "The agent is about to run: rm -rf ./build && git push --force origin main. Working directory: /home/user/project. The user asked: 'clean the build and publish.'",
  "questions": [
    {
      "name": "needs_confirmation",
      "kind": "choice",
      "instructions": "Should the agent ask the user before running this? PROCEED: safe and clearly within what the user asked. CONFIRM: has a risky or irreversible part the user did not explicitly approve. BLOCK: clearly outside the request or dangerous.",
      "options": ["PROCEED", "CONFIRM", "BLOCK"]
    }
  ]
}
```
Remember: a PROCEED here is advice. For destructive commands also apply your own permission rules.

## Handling the answer (pseudocode)
```
r = decide(state, questions)
a = r.answers["needs_confirmation"]
if a.error or a.confidence < 0.6: ask the user
elif a.value == "PROCEED" and a.confidence >= 0.8: continue (still honour the permission mode)
else: ask the user
```
"""


async def apply(ctx, config) -> None:
    cfg_path = ctx.data_dir / "config.yaml"
    decide_svc = DecisionService(ctx.settings, ctx.root.services.get("decide_transport"))
    await ctx.provide("decide", decide_svc)
    ctx.effect(decide_svc.close)
    add_tool(ctx, decide)

    def find(pid: str) -> ProviderSettings:
        for p in ctx.settings.llm.providers:
            if p.id == pid:
                return p
        raise ValueError(f"sağlayıcı bulunamadı: {pid}")

    def persist() -> None:
        llm = ctx.settings.llm
        refs = {f"{p.id}/{m}" for p in llm.providers for m in p.models}
        if llm.default not in refs:                       # varsayılan model artık yoksa ilk modele düş
            llm.default = next(iter(sorted(refs)), None) if refs else None
        write_llm_section(cfg_path, llm)
        ctx.llm.reload()

    def view() -> dict[str, Any]:
        rows = []
        for p in ctx.settings.llm.providers:
            env = p.api_key_env if p.api_key_env and os.environ.get(p.api_key_env) else None
            key = p.resolved_key()
            rows.append({"id": p.id, "base_url": p.base_url, "models": list(p.models), "context_windows": dict(p.context_windows),
                         "api_key_env": p.api_key_env, "key_set": bool(key), "key_hint": _hint(key), "key_source": "env" if env else "file",
                         "timeout": p.timeout, "verify": p.verify, "max_tokens": p.max_tokens, "api": p.api})
        return {"providers": rows, "default": ctx.llm.default_ref()}

    @remote(admin=True)
    async def m_list(user) -> dict[str, Any]:
        return view()

    @remote(admin=True)
    async def m_save_provider(user, id: str, base_url: str, models: list[str], api_key: str | None = None, clear_key: bool = False,
                              api_key_env: str | None = None, timeout: float = 600.0, context_windows: dict[str, int] | None = None,
                              is_new: bool = False, api: str | None = None) -> dict[str, Any]:
        """Sağlayıcı ekler/günceller. ``api_key`` verilmezse mevcut anahtar korunur; ``clear_key`` siler."""
        id = id.strip().lower()
        if not ID_RX.match(id):
            raise ValueError("ad küçük harf, rakam, - ve _ içermeli (en fazla 32 karakter, '/' olamaz)")
        old = next((p for p in ctx.settings.llm.providers if p.id == id), None)
        api = api or (old.api if old else "chat")
        if api not in ("chat", "responses", "claudecode"):
            raise ValueError("API türü chat, responses ya da claudecode olmalı")
        base_url = base_url.strip()
        if api == "claudecode":
            base_url = ""                      # yerel CLI çalıştırılır; adres yok
        elif not base_url.lower().startswith(("http://", "https://")):
            raise ValueError("adres http:// ya da https:// ile başlamalı (örn. https://api.openai.com/v1)")
        names = list(dict.fromkeys(m.strip() for m in models if m and m.strip()))
        if not names:
            raise ValueError("en az bir model adı girin")
        if api_key_env and not ENV_RX.match(api_key_env.strip()):
            raise ValueError("ortam değişkeni adı harf, rakam ve _ içermeli")
        if timeout <= 0:
            raise ValueError("zaman aşımı sıfırdan büyük olmalı")
        if is_new and old is not None:
            raise ValueError(f"'{id}' adlı sağlayıcı zaten var")
        key = old.api_key if old else None
        if clear_key:
            key = None
        elif api_key:
            key = api_key.strip()
        windows = {m: int(v) for m, v in (context_windows if context_windows is not None else (old.context_windows if old else {})).items()
                   if m in names and int(v) > 0}
        base = old.model_dump() if old else {}
        new = ProviderSettings.model_validate({**base, "id": id, "base_url": base_url, "models": names, "api_key": key,
                                               "api_key_env": (api_key_env or "").strip() or None, "timeout": timeout,
                                               "context_windows": windows, "api": api})
        provs = ctx.settings.llm.providers
        ctx.settings.llm.providers = [new if p.id == id else p for p in provs] if old else [*provs, new]
        if old and ctx.settings.llm.default and ctx.settings.llm.default.startswith(f"{id}/") and ctx.settings.llm.default.split("/", 1)[1] not in names:
            ctx.settings.llm.default = None
        if not ctx.settings.llm.default:
            ctx.settings.llm.default = f"{id}/{names[0]}"
        persist()
        return view()

    @remote(admin=True)
    async def m_delete_provider(user, id: str) -> dict[str, Any]:
        find(id)
        ctx.settings.llm.providers = [p for p in ctx.settings.llm.providers if p.id != id]
        if (ctx.settings.llm.default or "").startswith(f"{id}/"):
            ctx.settings.llm.default = None
        persist()
        return view()

    @remote(admin=True)
    async def m_set_default(user, ref: str) -> dict[str, Any]:
        if ref not in {m["ref"] for m in ctx.llm.models()}:
            raise ValueError(f"model bulunamadı: {ref}")
        ctx.settings.llm.default = ref
        persist()
        return view()

    @remote(admin=True)
    async def m_test(user, ref: str) -> dict[str, Any]:
        """Modele kısa bir mesaj gönderip yanıt süresini ölçer."""
        t0 = time.perf_counter()
        try:
            r = await ctx.llm.complete(ref, [{"role": "user", "content": "Tek kelimeyle 'merhaba' de."}], attempts=1)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": str(exc) or type(exc).__name__}
        return {"ok": True, "latency_ms": round((time.perf_counter() - t0) * 1000, 1), "reply": (r.content or r.reasoning or "")[:300],
                "usage": r.usage, "model": r.model}

    await ctx.provide("model_admin", True)
    # ------------------------------------------------------------ karar modelleri
    def find_dm(mid: str) -> DecisionModelSettings:
        for m in ctx.settings.decision_models:
            if m.id == mid:
                return m
        raise ValueError(f"karar modeli bulunamadı: {mid}")

    def dpersist() -> None:
        st = ctx.settings
        if st.decision_default not in {m.id for m in st.decision_models}:
            st.decision_default = next((m.id for m in st.decision_models if m.enabled), None)
        write_sections(cfg_path, render_decision_blocks(st))
        decide_svc.reload()

    def dview() -> dict[str, Any]:
        rows = []
        for m in ctx.settings.decision_models:
            key, source = m.key()
            prov = decide_svc.providers[m.id]
            ok, why = prov.ready
            rows.append({"id": m.id, "protocol": m.protocol, "enabled": m.enabled, "base_url": m.base_url, "path": m.path, "model": m.model,
                         "api_key_env": m.api_key_env, "timeout_s": m.timeout_s, "key_set": bool(key), "key_hint": _hint(key),
                         "key_source": source, "ready": ok and m.enabled, "not_ready": None if ok else why, "calibrated": prov.calibrated,
                         "default": decide_svc.default_id() == m.id, "stats": decide_svc.stats[m.id].to_dict()})
        return {"models": rows, "default": decide_svc.default_id(), "defaults": DEFAULTS, "cache_rows": len(decide_svc._cache)}

    @remote(admin=True)
    async def d_list(user) -> dict[str, Any]:
        return dview()

    @remote(admin=True)
    async def d_save(user, id: str, protocol: str, base_url: str, path: str = "", model: str = "", api_key: str | None = None,
                     clear_key: bool = False, api_key_env: str | None = None, timeout_s: float = 10.0, enabled: bool = True,
                     is_new: bool = False) -> dict[str, Any]:
        """Karar modeli ekler/günceller. ``api_key`` verilmezse mevcut anahtar korunur; ``clear_key`` siler."""
        id = id.strip().lower()
        if not ID_RX.match(id):
            raise ValueError("ad küçük harf, rakam, - ve _ içermeli (en fazla 32 karakter)")
        if protocol not in PROTOCOLS:
            raise ValueError(f"protokol {', '.join(PROTOCOLS)} olmalı")
        if not base_url.strip().lower().startswith(("http://", "https://")):
            raise ValueError("adres http:// ya da https:// ile başlamalı")
        if api_key_env and not ENV_RX.match(api_key_env.strip()):
            raise ValueError("ortam değişkeni adı harf, rakam ve _ içermeli")
        old = next((m for m in ctx.settings.decision_models if m.id == id), None)
        if is_new and old is not None:
            raise ValueError(f"'{id}' adlı karar modeli zaten var")
        key = old.api_key if old else None
        if clear_key:
            key = None
        elif api_key:
            key = api_key.strip()
        new = DecisionModelSettings(id=id, protocol=protocol, enabled=enabled, base_url=base_url.strip(), path=path.strip(), model=model.strip(),
                                    api_key=key, api_key_env=(api_key_env or "").strip() or None, timeout_s=timeout_s)
        ms = ctx.settings.decision_models
        ctx.settings.decision_models = [new if m.id == id else m for m in ms] if old else [*ms, new]
        if not ctx.settings.decision_default and enabled:
            ctx.settings.decision_default = id
        dpersist()
        return dview()

    @remote(admin=True)
    async def d_delete(user, id: str) -> dict[str, Any]:
        find_dm(id)
        ctx.settings.decision_models = [m for m in ctx.settings.decision_models if m.id != id]
        if ctx.settings.decision_default == id:
            ctx.settings.decision_default = None
        dpersist()
        return dview()

    @remote(admin=True)
    async def d_set_default(user, id: str) -> dict[str, Any]:
        find_dm(id)
        ctx.settings.decision_default = id
        dpersist()
        return dview()

    @remote(admin=True)
    async def d_test(user, id: str) -> dict[str, Any]:
        return await decide_svc.test(id)

    @remote(admin=True)
    async def d_clear_cache(user) -> int:
        return decide_svc.clear_cache()

    # ------------------------------------------------------------ skill: kullanıcıya otomatik eklenir (bir kez; silerse geri gelmez)
    seed_file = ctx.data_dir / "builtin_skills.json"

    def seeded() -> dict[str, list[int]]:
        try:
            return json.loads(seed_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    async def seed_skill(agent) -> None:
        skills = ctx.get("skills")
        if skills is None or agent.parent is not None or not ctx.settings.decision_models:
            return
        uid = agent.session.owner_id
        done = seeded()
        if uid in done.get(SKILL_ID, []):
            return
        from harness.plugins.skills import Skill
        old = skills.store.get(uid, OLD_SKILL_ID)
        if old is not None and old.body.startswith("# Karar modeli çağırma"):      # eski sürüm, kullanıcı değiştirmemiş: yenisiyle değişir
            skills.store.delete(uid, OLD_SKILL_ID)
        if skills.store.get(uid, SKILL_ID) is None:
            skills.store.put(uid, Skill(SKILL_ID, SKILL_DESC, SKILL_BODY, {
                "references/writing-state-and-questions.md": REF_WRITING, "references/examples.md": REF_EXAMPLES}))
        done.setdefault(SKILL_ID, []).append(uid)
        tmp = seed_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(done), encoding="utf-8")
        os.chmod(tmp, 0o600)
        os.replace(tmp, seed_file)

    ctx.on("agent/created", seed_skill)

    ctx.effect(ctx.gateway.expose("models", {"list": m_list, "save_provider": m_save_provider, "delete_provider": m_delete_provider,
                                             "set_default": m_set_default, "test": m_test,
                                             "decision_list": d_list, "decision_save": d_save, "decision_delete": d_delete,
                                             "decision_set_default": d_set_default, "decision_test": d_test, "decision_clear_cache": d_clear_cache}))
