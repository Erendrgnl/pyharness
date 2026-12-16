"""Gerçek model olmadan denemek için OpenAI uyumlu sahte model servisi.

    python scripts/mock_llm.py --port 8001 [--api-key gizli]

config.yaml içinde base_url: http://127.0.0.1:8001/v1 yapın. Komutlar:
    !bash <komut>           → bash aracını çağırır
    !yaz <yol> <içerik>     → write_file aracını çağırır
    !alt <görev1> | <görev2> → spawn_agents ile alt ajan başlatır
    !uzman <ad> <görev>     → tanımlı alt ajanı (profil) çağırır
    !oku <yol>              → read_file (çalışma dizini dışı için izin istenir)
    !uzun                   → uzun bir markdown yanıtı akıtır
    !göster <yol>           → present_file aracını çağırır (dosya kartı)
    !demo                   → tablo, kod, diff, mermaid, görsel ve video içeren zengin bir markdown yanıtı
    !görev <cron> <talimat> → schedule_create aracını çağırır
    diğer her şey           → metni yankılar (akıl yürütme parçasıyla)
"""
from __future__ import annotations

import argparse
import asyncio
import json
import random
import uuid

import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, StreamingResponse
from starlette.routing import Route

API_KEY: str | None = None

DEMO = """## Zengin gösterim denemesi

Aşağıda **tablo**, `satır içi kod`, kod blokları, diff, diyagram ve medya var.

| Özellik | Durum | Not |
|---|---|---|
| Kod renklendirme | tamam | highlight.js |
| Diyagram | tamam | mermaid |

```python
def fib(n: int) -> int:
    # küçük bir örnek
    a, b = 0, 1
    for _ in range(n):
        a, b = b, a + b
    return a

print([fib(i) for i in range(10)])
```

```diff
- eski = 1
+ yeni = 2
```

```mermaid
graph LR
  A[Kullanıcı] --> B{Ajan}
  B -->|araç| C[present_file]
  B -->|metin| D[Sohbet]
```

![küçük görsel](demo/gorsel.png)

![klip](demo/klip.webm)

[Raporu aç](demo/rapor.docx) ve [tabloyu aç](demo/tablo.xlsx).
"""


def _agents_from_prompt(messages: list[dict]) -> list[str]:
    sys = str(messages[0].get("content") or "")
    if "Kullanılabilir ajanlar" not in sys:
        return []
    lines = sys.split("Kullanılabilir ajanlar", 1)[1].splitlines()[1:]
    names: list[str] = []
    for ln in lines:                      # liste, ilk "- " ile başlamayan satırda (boş satır, başlık) biter
        if not ln.startswith("- "):
            break
        if ":" in ln and "(tanımlı" not in ln:
            names.append(ln[2:].split(":", 1)[0])
    return names


def orchestrate(messages: list[dict]) -> dict:
    """Proje orkestratörü: plan → çalıştır → bitir (5 görevli, paralel + bağımlı)."""
    n = sum(1 for m in messages if m["role"] == "tool")
    ag = _agents_from_prompt(messages) or [None]
    pick = lambda i: ag[i % len(ag)]  # noqa: E731
    if n == 0:
        tasks = [
            {"key": "arastirma", "title": "Pazar araştırması", "description": "Pazar ve rakipleri araştır.", "agent": pick(0)},
            {"key": "veri", "title": "Veri analizi", "description": "Satış verisini analiz et.", "agent": pick(1)},
            {"key": "gorsel", "title": "Grafikleri hazırla", "description": "Ana bulgular için grafikler üret.", "agent": pick(2)},
            {"key": "taslak", "title": "Rapor taslağı", "description": "Araştırma ve analizi birleştir.", "depends_on": ["arastirma", "veri"], "agent": pick(3)},
            {"key": "rapor", "title": "Nihai rapor", "description": "Taslak ve grafiklerle raporu tamamla.", "depends_on": ["taslak", "gorsel"], "agent": pick(0)},
        ]
        return {"content": "Görevleri planlıyorum: iki bağımsız kol paralel çalışacak.", "tool": ("project_plan", {"tasks": tasks})}
    if n == 1:
        return {"content": "Plan hazır, görevleri başlatıyorum.", "tool": ("project_run", {})}
    if n == 2:
        return {"content": "Sonuçlar tamam; raporu yazıyorum.", "tool": ("project_finish", {"summary": "## Proje özeti\n\nBeş görev tamamlandı:\n\n- **Araştırma** ve **veri analizi** paralel yürüdü\n- Taslak ikisini birleştirdi\n- Nihai rapor grafiklerle teslim edildi\n", "status": "done"})}
    return {"content": "Proje tamamlandı."}


def decide(messages: list[dict], tools: list[dict] | None = None) -> dict:
    if any((t.get("function") or {}).get("name") == "project_plan" for t in tools or []):
        return orchestrate(messages)
    last = messages[-1]
    first_user = next((m for m in messages if m["role"] == "user"), {})
    if str(first_user.get("content") or "").startswith("Proje görevi:"):
        body = str(first_user["content"])
        title = body.split("Görev (", 1)[1].split("\n", 1)[0] if "Görev (" in body else "görev"
        if last["role"] == "tool":
            return {"content": f"Tamamlandı — {title}\n\nBulgular özetlendi; çıktılar `projeler/` altına yazıldı.", "delay": 1.2}
        return {"content": f"{title} üzerinde çalışıyorum…", "delay": 2.2, "tool": ("bash", {"command": "echo çalışıyor && sleep 1"})}
    if last["role"] == "tool":
        return {"content": f"Araç tamamlandı. Sonuç:\n```\n{str(last['content'])[:800]}\n```"}
    text = str(last.get("content") or "")
    if "alt ajansın" in text and "Görev:\n" in text:
        task = text.split("Görev:\n", 1)[1]
        return {"content": f"Alt ajan görevi tamamladı: {task}"}
    if text.startswith("!bash "):
        return {"tool": ("bash", {"command": text[6:]})}
    if text.startswith("!yaz "):
        _, path, *rest = text.split(" ", 2)
        return {"tool": ("write_file", {"path": path, "content": rest[0] if rest else ""})}
    if text.startswith("!alt "):
        return {"tool": ("spawn_agents", {"tasks": [{"task": t.strip()} for t in text[5:].split("|") if t.strip()]})}
    if text.startswith("!uzman "):
        _, agent, *rest = text.split(" ", 2)
        return {"tool": ("spawn_agents", {"tasks": [{"task": rest[0] if rest else "incele", "agent": agent}]})}
    if text.startswith("!oku "):
        return {"tool": ("read_file", {"path": text[5:].strip()})}
    if text.startswith("!göster "):
        return {"tool": ("present_file", {"path": text[8:].strip()})}
    if text.startswith("!demo"):
        return {"content": DEMO}
    if text.startswith("!uzun"):
        body = "\n\n".join(f"## Bölüm {i}\nBu bir **uzun** yanıt satırıdır; `kod` ve metin içerir. " * 3 for i in range(40))
        return {"content": body + "\n```python\nprint('merhaba')\n```"}
    if text.startswith("!görev "):
        parts = text[7:].split(" ")
        return {"tool": ("schedule_create", {"name": "deneme", "cron": " ".join(parts[:5]), "prompt": " ".join(parts[5:]) or "merhaba"})}
    return {"reasoning": "Kullanıcının mesajını yankılamaya karar verdim.", "content": f"**Mock yanıt:** {text}"}


async def completions(request: Request):
    if API_KEY and request.headers.get("authorization") != f"Bearer {API_KEY}":
        return JSONResponse({"error": {"message": "invalid api key"}}, status_code=401)
    body = await request.json()
    plan = decide(body["messages"], body.get("tools"))

    async def gen():
        def frame(delta, finish=None):
            d = {"id": "mock", "object": "chat.completion.chunk", "model": body["model"],
                 "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}
            if finish:
                d["usage"] = {"prompt_tokens": random.randint(700, 2400), "completion_tokens": random.randint(120, 620)}
            return "data: " + json.dumps(d, ensure_ascii=False) + "\n\n"
        await asyncio.sleep(plan.get("delay", 0))
        for i in range(0, len(plan.get("reasoning", "")), 8):
            yield frame({"reasoning_content": plan["reasoning"][i:i + 8]})
            await asyncio.sleep(0.02)
        content = plan.get("content", "")
        step = 6 if len(content) < 2000 else 12
        for i in range(0, len(content), step):
            yield frame({"content": content[i:i + step]})
            await asyncio.sleep(0.02 if len(content) < 2000 else 0.002)
        if "tool" in plan:
            name, args = plan["tool"]
            yield frame({"tool_calls": [{"index": 0, "id": f"call_{uuid.uuid4().hex[:8]}", "type": "function",
                                         "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)}}]})
            yield frame({}, "tool_calls")
        else:
            yield frame({}, "stop")
        yield "data: [DONE]\n\n"

    return StreamingResponse(gen(), media_type="text/event-stream")


async def models(request: Request):
    return JSONResponse({"data": [{"id": "mock-model", "object": "model"}]})


app = Starlette(routes=[Route("/v1/chat/completions", completions, methods=["POST"]), Route("/v1/models", models)])

if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--port", type=int, default=8001)
    p.add_argument("--api-key")
    a = p.parse_args()
    API_KEY = a.api_key
    uvicorn.run(app, host="127.0.0.1", port=a.port)
