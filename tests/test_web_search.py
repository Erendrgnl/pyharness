"""Web arama eklentisi: Tavily (sahte), Jev ile sınıflandırma, sınıflandırmasız yedek yol, web_fetch ve SSRF korumaları."""
from __future__ import annotations

import json

import httpx
import pytest
import pytest_asyncio
from conftest import CONFIG
from fake_llm import FakeLLM, call, text
from harness.app import build
from harness.plugins.web_search import canonical, html_to_text

DM = """
decision_models:
  - {id: jev, protocol: systemone, base_url: "https://api.test/v1", path: /systemone, model: jev, api_key: sk-test-1234abcd}
decision_default: jev
"""

RESULTS = [
    {"title": "Antalya gezi rehberi: 3 günde ne yapılır", "url": "https://gezigunlugum.example/antalya-3-gun?utm_source=x", "snippet": "Geçen yaz gittik, harika bir deneyimdi."},
    {"title": "Antalya Kültür ve Turizm İl Müdürlüğü", "url": "https://antalya.ktb.gov.tr/", "snippet": "Resmî duyurular ve müze saatleri."},
    {"title": "Antalya gezi rehberi: 3 günde ne yapılır", "url": "https://www.gezigunlugum.example/antalya-3-gun/", "snippet": "kopya"},
    {"title": "En iyi Antalya otelleri - hemen rezervasyon", "url": "https://otelfirsat.example/antalya", "snippet": "%50 indirim!"},
    {"title": "Antalya forumu", "url": "https://www.reddit.com/r/antalya/comments/1", "snippet": "Önerileriniz?"},
]


class Search:
    def __init__(self) -> None:
        self.calls: list[str] = []
        self.rows = RESULTS

    async def __call__(self, query: str, n: int):
        self.calls.append(query)
        return self.rows


class Jev:
    """Soru adına göre cevap verir: sorgu → profil, sonuç → tür (alan adına göre)."""

    def __init__(self) -> None:
        self.requests: list[dict] = []
        self.profile = ("DENEYIM_TOPLULUK", 0.9)
        self.fail = False
        self.transport = httpx.MockTransport(self._handle)

    def _handle(self, request: httpx.Request) -> httpx.Response:
        if self.fail:
            return httpx.Response(500, text="x")
        body = json.loads(request.content)
        self.requests.append(body)
        answers = {}
        for name in body["questions"]:
            if name == "kaynak_ihtiyaci":
                top, conf = self.profile
                answers[name] = {"type": "choice", "choice": top, "probabilities": {top: 0.9, "GENEL": 0.1}, "confidence": conf}
            else:
                state = body["state"]
                top = "TICARI" if "otelfirsat" in state else "BLOG_DENEYIM"
                answers[name] = {"type": "choice", "choice": top, "probabilities": {top: 0.85, "DIGER": 0.15}, "confidence": 0.8}
        return httpx.Response(200, json={"model": "jev", "answers": answers, "usage": {"input_tokens": 50}})


@pytest_asyncio.fixture
async def wapp(tmp_path):
    search, jev, llm = Search(), Jev(), FakeLLM()
    data = tmp_path / "data"
    data.mkdir()
    (data / "config.yaml").write_text(CONFIG + DM, encoding="utf-8")

    async def resolver(host: str):
        return {"private.example": ["10.0.0.5"], "mixed.example": ["93.184.216.34", "127.0.0.1"]}.get(host, ["93.184.216.34"])

    pages: dict[str, httpx.Response] = {}

    def fetch_handler(request: httpx.Request) -> httpx.Response:
        return pages.get(str(request.url)) or httpx.Response(404, text="yok")

    root, _ = await build(data, extra_services={
        "llm_transport": llm.transport, "decide_transport": jev.transport, "web_search_backend": search,
        "web_resolver": resolver, "web_fetch_transport": httpx.MockTransport(fetch_handler)})
    yield root, search, jev, llm, pages
    await root.dispose()


async def test_classified_ranking_experience_vs_official(wapp):
    root, search, jev, _, _ = wapp
    svc = root.services["web_search"]
    out = await svc.search("antalya gezi planı 3 gün")
    assert out["classified"] and out["classification"]["query_need"] == "DENEYIM_TOPLULUK"
    urls = [r["url"] for r in out["results"]]
    assert len(urls) == 4                                              # kopya (www + eğik çizgi + utm) elendi
    assert urls[0].startswith("https://gezigunlugum.example/")        # deneyim aramasında blog önde
    by_type = {r["url"]: r for r in out["results"]}
    gov = by_type["https://antalya.ktb.gov.tr/"]
    assert gov["classified_by"] == "kural" and gov["source_type"] == "RESMI_KURUM"
    assert by_type["https://otelfirsat.example/antalya"]["source_type"] == "TICARI"
    assert urls[-1] == "https://otelfirsat.example/antalya"          # ticari sayfa en sonda
    # kural çözen alan adları (gov, reddit) Jev'e gitmedi: sorgu + 2 sonuç
    assert len(jev.requests) == 3 and out["classification"]["by_rule"] == 2 and out["classification"]["by_model"] == 2


async def test_official_query_prefers_institutions(wapp):
    root, _, jev, _, _ = wapp
    jev.profile = ("RESMI_KESIN", 0.95)
    out = await root.services["web_search"].search("müze giriş ücretleri ve çalışma saatleri")
    assert out["classification"]["query_need"] == "RESMI_KESIN"
    assert out["results"][0]["url"] == "https://antalya.ktb.gov.tr/"
    assert out["results"][-1]["source_type"] in ("TICARI", "BLOG_DENEYIM", "FORUM")


async def test_low_confidence_keeps_ddg_order(wapp):
    root, _, jev, _, _ = wapp
    jev.profile = ("RESMI_KESIN", 0.0)                 # güven 0: profil etkisiz, sıra aramanın verdiği sıra
    out = await root.services["web_search"].search("belirsiz arama")
    assert [r["ddg_rank"] for r in out["results"]] == sorted(r["ddg_rank"] for r in out["results"])


async def test_classify_disabled_in_config(wapp):
    root, _, jev, _, _ = wapp
    svc = root.services["web_search"]
    svc.cfg.classify = False
    out = await svc.search("her ne ise")
    assert not out["classified"] and "kapalı" in out["note"] and not jev.requests
    assert "source_type" not in out["results"][0] and [r["ddg_rank"] for r in out["results"]] == [1, 2, 3, 4]


async def test_no_decision_model_falls_back(tmp_path):
    search = Search()
    data = tmp_path / "data"
    data.mkdir()
    (data / "config.yaml").write_text(CONFIG, encoding="utf-8")                          # karar modeli yok
    root, _ = await build(data, extra_services={"llm_transport": FakeLLM().transport, "web_search_backend": search})
    try:
        out = await root.services["web_search"].search("antalya")
        assert not out["classified"] and "karar modeli yok" in out["note"] and len(out["results"]) == 4
    finally:
        await root.dispose()


async def test_decision_failure_falls_back_without_error(wapp):
    root, _, jev, _, _ = wapp
    jev.fail = True
    out = await root.services["web_search"].search("jev cöktü")
    assert len(out["results"]) == 4 and [r["ddg_rank"] for r in out["results"]] == [1, 2, 3, 4]
    assert out["classified"] is True or "yanıt vermedi" in out["note"]       # kural çözülenler sınıflı kalabilir, hata yok
    for r in out["results"]:
        if r.get("classified_by") == "model":
            pytest.fail("çöken modelden sınıf gelmemeli")


async def test_empty_results(wapp):
    root, search, _, _, _ = wapp
    search.rows = []
    out = await root.services["web_search"].search("hiçbir şey")
    assert out["results"] == [] and out["note"]


def test_canonical_and_html_to_text():
    assert canonical("https://www.A.com/x/?utm_source=1&id=2#frag") == "https://a.com/x?id=2"
    title, body = html_to_text("<html><head><title> Başlık </title><style>x{}</style></head><body><nav>menü</nav>"
                               "<h1>Ana</h1><p>Merhaba <b>dünya</b></p><script>alert(1)</script><ul><li>bir</li></ul><footer>alt</footer></body></html>")
    assert title == "Başlık" and "menü" not in body and "alert" not in body and "alt" not in body
    assert "# Ana" in body and "Merhaba dünya" in body and "- bir" in body


async def test_fetch_ok_redirect_and_limits(wapp):
    root, _, _, _, pages = wapp
    svc = root.services["web_search"]
    pages["https://a.example/page"] = httpx.Response(302, headers={"location": "/son"})
    pages["https://a.example/son"] = httpx.Response(200, headers={"content-type": "text/html; charset=utf-8"},
                                                    content="<title>T</title><p>Gövde metni</p>".encode())
    out = await svc.fetch("https://a.example/page")
    assert out["final_url"] == "https://a.example/son" and out["title"] == "T" and "Gövde metni" in out["content"] and "güvenilmeyen" in out["warning"]
    pages["https://a.example/uzun"] = httpx.Response(200, headers={"content-type": "text/plain"}, content=("x" * 5000).encode())
    out = await svc.fetch("https://a.example/uzun", max_chars=1000)
    assert out["truncated"] and len(out["content"]) == 1000
    pages["https://a.example/pdf"] = httpx.Response(200, headers={"content-type": "application/pdf"}, content=b"%PDF")
    with pytest.raises(ValueError, match="desteklenmeyen"):
        await svc.fetch("https://a.example/pdf")
    pages["https://a.example/loop"] = httpx.Response(302, headers={"location": "/loop"})
    with pytest.raises(ValueError, match="yönlendirme"):
        await svc.fetch("https://a.example/loop")
    with pytest.raises(ValueError, match="HTTP 404"):
        await svc.fetch("https://a.example/yok")


@pytest.mark.parametrize("url", [
    "file:///etc/passwd", "ftp://a.example/x", "http://localhost/x", "http://127.0.0.1/x", "http://10.1.2.3/x", "http://169.254.169.254/latest/meta-data",
    "http://[::1]/x", "http://[::ffff:127.0.0.1]/x", "http://private.example/x", "http://mixed.example/x", "https://u:p@a.example/x",
    "http://a.example:22/x", "http://intranet.local/x", "http://0.0.0.0/x"])
async def test_fetch_blocks_ssrf(wapp, url):
    svc = wapp[0].services["web_search"]
    with pytest.raises(ValueError):
        await svc.fetch(url)


async def test_ssrf_redirect_to_private_is_blocked(wapp):
    root, _, _, _, pages = wapp
    pages["https://a.example/r"] = httpx.Response(302, headers={"location": "http://169.254.169.254/latest"})
    with pytest.raises(ValueError, match="özel/yerel"):
        await root.services["web_search"].fetch("https://a.example/r")


async def test_tools_via_agent(wapp):
    root, search, jev, llm, pages = wapp
    user = await root.services["auth"].create_user("ayse", "parola1234", "user")
    pages["https://a.example/p"] = httpx.Response(200, headers={"content-type": "text/html"}, content=b"<p>icerik</p>")
    llm.script = [call("web_search", query="antalya gezi"), call("web_fetch", url="https://a.example/p"), text("tamam")]
    agent = await root.services["agents"].create(user["id"], origin="web", mode="read-only")
    await agent.run("araştır", timeout=10)
    results = [json.loads(e["data"]["content"]) for e in agent.session.events if e["type"] == "tool/result"]
    assert results[0]["classified"] and results[0]["results"][0]["source_type"]
    assert results[1]["content"] == "icerik"
    assert "# Web arama" in llm.requests[0]["messages"][0]["content"]          # sistem prompt bölümü


# ------------------------------------------------------------------ Tavily
def _tavily_svc(wapp, handler, monkeypatch, key="tvly-test-secret"):
    svc = wapp[0].services["web_search"]
    if key:
        monkeypatch.setenv("TAVILY_API_KEY", key)
    else:
        monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    svc.tavily_transport = httpx.MockTransport(handler)
    return svc


async def test_tavily_maps_results_and_sends_bearer(wapp, monkeypatch):
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.headers["authorization"], json.loads(request.content)))
        return httpx.Response(200, json={"results": [
            {"title": "Resmi", "url": "https://antalya.ktb.gov.tr/", "content": "müze saatleri", "score": 0.9},
            {"title": "Reklam", "url": "https://www.bing.com/aclick?ld=x", "content": "ad", "score": 0.5},
            {"title": "Blog", "url": "https://gezi.example/a", "content": "deneyim", "score": 0.4}]})

    svc = _tavily_svc(wapp, handler, monkeypatch)
    rows = await svc._tavily("antalya müze", 10)
    assert [r["url"] for r in rows] == ["https://antalya.ktb.gov.tr/", "https://gezi.example/a"]
    assert rows[0]["engine"] == "tavily" and rows[0]["snippet"] == "müze saatleri"
    auth, body = seen[0]
    assert auth == "Bearer tvly-test-secret" and body["query"] == "antalya müze" and body["search_depth"] == "basic" and body["include_answer"] is False


async def test_tavily_end_to_end_through_search(wapp, monkeypatch):
    root, *_ = wapp
    svc = _tavily_svc(wapp, lambda r: httpx.Response(200, json={"results": [
        {"title": "Gezi", "url": "https://gezi.example/a", "content": "deneyim yazısı"}]}), monkeypatch)
    svc.backend = svc._tavily                                  # fixture sahte arama motorunu enjekte eder; gerçek yolu seç
    out = await svc.search("antalya gezi")
    assert out["search_engine"] == "tavily" and out["results"][0]["url"] == "https://gezi.example/a" and out["classified"]


@pytest.mark.parametrize("status,msg", [(401, "geçersiz"), (429, "HTTP 429"), (432, "HTTP 432"), (500, "HTTP 500")])
async def test_tavily_errors_are_clear_and_never_leak_key(wapp, monkeypatch, status, msg):
    svc = _tavily_svc(wapp, lambda r: httpx.Response(status, json={"detail": {"error": "x"}}), monkeypatch)
    with pytest.raises(ValueError, match=msg) as e:
        await svc._tavily("q", 5)
    assert "tvly-test-secret" not in str(e.value)


async def test_tavily_without_key(wapp, monkeypatch):
    svc = _tavily_svc(wapp, lambda r: pytest.fail("anahtarsız istek atılmamalı"), monkeypatch, key=None)
    with pytest.raises(ValueError, match="TAVILY_API_KEY"):
        await svc._tavily("q", 5)


async def test_tavily_empty_and_bad_payload(wapp, monkeypatch):
    svc = _tavily_svc(wapp, lambda r: httpx.Response(200, json={"results": []}), monkeypatch)
    assert await svc._tavily("q", 5) == []
    svc.tavily_transport = httpx.MockTransport(lambda r: httpx.Response(200, json={"oops": 1}))
    with pytest.raises(ValueError, match="results"):
        await svc._tavily("q", 5)
