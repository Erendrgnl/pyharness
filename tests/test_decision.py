"""Karar modelleri: System One / decisions protokolleri, model zinciri, önbellek, yönetim RPC'leri, decide aracı ve skill."""
from __future__ import annotations

import json
import os
import stat

import httpx
import pytest
import pytest_asyncio
import yaml
from conftest import CONFIG, POSIX_PERMS
from fake_llm import FakeLLM, call, text
from harness.app import build
from harness.decision import DecideError, choice, predicate, score
from test_http import H, client, login


class FakeJev:
    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.status = 200
        self.answers = {
            "guven": {"type": "choice", "choice": "yuksek", "probabilities": {"yuksek": 0.8, "orta": 0.15, "dusuk": 0.05}, "confidence": 0.9},
            "resmi": {"type": "noul", "noul": 0.97},
            "kalite": {"type": "score", "score": 2.7, "probabilities": {"0": 0.0, "1": 0.1, "2": 0.1, "3": 0.8}, "confidence": 0.8},
        }
        self.transport = httpx.MockTransport(self._handle)

    def _handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.status != 200:
            return httpx.Response(self.status, text="hata")
        return httpx.Response(200, json={"model": "jev", "answers": self.answers, "usage": {"input_tokens": 120, "output_tokens": 0, "cost": 0.000005}})


QUESTIONS = lambda: [  # noqa: E731
    choice("guven", "Kaynak ne kadar güvenilir?", {"yuksek": "resmi kurum", "orta": None, "dusuk": "bilinmeyen"}),
    predicate("resmi", "Resmî bir kurum mu?", true="kurum", false="değil"),
    score("kalite", "İçerik kalitesi?", [("kötü", None), ("zayıf", None), ("iyi", "düzgün"), ("çok iyi", None)]),
]

DM = """
decision_models:
  - {id: jev, protocol: systemone, base_url: "https://api.test/v1", path: /systemone, model: jev, api_key: sk-test-1234abcd}
decision_default: jev
"""


@pytest_asyncio.fixture
async def dapp(tmp_path):
    jev, llm = FakeJev(), FakeLLM()
    data = tmp_path / "data"
    data.mkdir()
    (data / "config.yaml").write_text(CONFIG + DM, encoding="utf-8")
    root, _ = await build(data, extra_services={"llm_transport": llm.transport, "decide_transport": jev.transport})
    yield root, jev, llm
    await root.dispose()


async def test_systemone_request_and_mapping(dapp):
    root, jev, _ = dapp
    d = await root.services["decide"].ask("example.gov.tr ana sayfası", QUESTIONS(), purpose="test")
    assert d.provider == "jev" and not d.cached and not d.failed
    req = jev.requests[0]
    assert req.url == "https://api.test/v1/systemone" and req.headers["authorization"] == "Bearer sk-test-1234abcd"
    body = json.loads(req.content)
    assert body["model"] == "jev" and body["state"] == "example.gov.tr ana sayfası"
    q = body["questions"]
    assert q["guven"] == {"type": "choice", "instructions": "Kaynak ne kadar güvenilir?", "criteria": {"yuksek": "resmi kurum", "orta": None, "dusuk": "bilinmeyen"}}
    assert q["resmi"]["type"] == "noul" and q["resmi"]["criteria"] == {"true": "kurum", "false": "değil"}
    g, r, k = d["guven"], d["resmi"], d["kalite"]
    assert g.value == "yuksek" and g.confidence == 0.9 and g.calibrated
    assert r.value is True and r.p_true == 0.97
    assert k.value == 2.7 and k.probabilities["çok iyi"] == 0.8


async def test_cache_and_fallback_to_next_model(dapp):
    root, jev, _ = dapp
    svc = root.services["decide"]
    a = await svc.ask("aynı", QUESTIONS())
    b = await svc.ask("aynı", QUESTIONS())
    assert not a.cached and b.cached and len(jev.requests) == 1
    # ikinci model: birincisi hata verince ona düşer
    seen = []

    def second(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"model": "m2", "answers": jev.answers})

    root.settings.decision_models.append(type(root.settings.decision_models[0])(id="yedek", protocol="systemone", base_url="https://yedek.test/v1", api_key="k"))
    svc.transport = httpx.MockTransport(lambda r: httpx.Response(500, text="x") if "api.test" in str(r.url) else second(r))
    root.settings.decision_models[0].timeout_s = 9          # yapılandırma değişti: model yeni taşıyıcıyla yeniden kurulur
    svc.reload()
    d = await svc.ask("başka", QUESTIONS())
    assert d.provider == "yedek" and d.fallback_from == ["jev"] and seen


async def test_all_fail_neutral_or_raise_and_bad_answers(dapp):
    root, jev, _ = dapp
    svc = root.services["decide"]
    jev.status = 429
    d = await svc.ask("y", QUESTIONS())
    assert d.failed and d.fallback_from == ["jev"] and d["guven"].confidence == 0.0 and d["guven"].error
    assert d["resmi"].probabilities == {"true": 0.5, "false": 0.5}
    with pytest.raises(DecideError, match="hız sınırı"):
        await svc.ask("z", QUESTIONS(), on_fail="raise")
    jev.status = 200
    jev.answers["guven"]["choice"] = "uydurma"                    # şema ihlali: sonuç reddedilir, nötr döner
    d = await svc.ask("w", QUESTIONS())
    assert "tanımsız seçenek" in svc.stats["jev"].last_error and d["guven"].error


async def test_no_model_or_no_key(dapp, monkeypatch):
    root, jev, _ = dapp
    svc = root.services["decide"]
    root.settings.decision_models[0].api_key = None
    svc.reload()
    d = await svc.ask("v", [predicate("resmi", "?")])
    assert d.failed and d.fallback_from == [] and d["resmi"].error and not jev.requests
    monkeypatch.setenv("JEV_KEY_TEST", "env-key-9999")
    root.settings.decision_models[0].api_key_env = "JEV_KEY_TEST"
    svc.reload()
    await svc.ask("v2", [predicate("resmi", "?")], cache=False)
    assert jev.requests[-1].headers["authorization"] == "Bearer env-key-9999"


async def test_decisions_wire_format(dapp):
    root, _, _ = dapp
    svc = root.services["decide"]
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(json.loads(request.content))
        return httpx.Response(200, json={"model": "m", "answers": [
            {"type": "choice", "name": "guven", "choice": "orta", "probabilities": [{"value": "orta", "probability": 0.6}, {"value": "yuksek", "probability": 0.4}], "confidence": 0.7},
            {"type": "predicate", "name": "resmi", "probability": 0.1},
            {"type": "score", "name": "kalite", "score": 0.4, "probabilities": [{"value": 0, "label": "kötü", "probability": 0.6}, {"value": 1, "label": "zayıf", "probability": 0.4}], "confidence": 0.6}]})

    root.settings.decision_models.append(type(root.settings.decision_models[0])(id="oa", protocol="decisions", base_url="https://oa.test/v1", model="d1", api_key="k"))
    svc.transport = httpx.MockTransport(handler)
    svc.reload()
    d = await svc.ask({"alan": "ornek.com"}, QUESTIONS(), model="oa")
    assert d.provider == "oa" and calls[0]["input"][0]["content"] == [{"type": "input_json", "data": {"alan": "ornek.com"}}]
    assert d["guven"].value == "orta" and d["resmi"].value is False


async def test_question_validation(dapp):
    root, _, _ = dapp
    svc = root.services["decide"]
    with pytest.raises(ValueError):
        await svc.ask("s", [])
    with pytest.raises(ValueError, match="benzersiz"):
        await svc.ask("s", [predicate("a", "?"), predicate("a", "?")])
    with pytest.raises(ValueError, match="bulunamadı"):
        await svc.ask("s", [predicate("a", "?")], model="yok")


async def test_admin_rpc_persist_and_secrets(dapp):
    root, jev, _ = dapp
    await root.services["auth"].create_user("ayse", "parola1234", "admin")
    cfg = root.data_dir / "config.yaml"
    async with client(root) as c:
        await login(c)
        post = lambda m, **a: c.post(f"/api/rpc/models/{m}", headers=H, json={"args": a})   # noqa: E731
        st = (await post("decision_list")).json()["result"]
        j = st["models"][0]
        assert j["key_hint"] == "…abcd" and j["default"] and "sk-test" not in json.dumps(st)
        r = await post("decision_save", id="jev", protocol="systemone", base_url="https://api.test/v1", model="jev-2")        # anahtar korunur
        assert r.json()["ok"] and yaml.safe_load(cfg.read_text(encoding="utf-8"))["decision_models"][0]["api_key"] == "sk-test-1234abcd"
        assert not POSIX_PERMS or stat.S_IMODE(os.stat(cfg).st_mode) == 0o600
        data = yaml.safe_load(cfg.read_text(encoding="utf-8"))
        assert data["llm"]["default"] == "fake/m1" and data["scheduler"]["timezone"] == "Europe/Istanbul"   # diğer bölümler sağlam
        r = await post("decision_save", id="yeni", protocol="decisions", base_url="https://oa.test/v1", api_key="k-9999-aaaa", is_new=True)
        assert {m["id"] for m in r.json()["result"]["models"]} == {"jev", "yeni"}
        for bad in ({"id": "Kötü", "protocol": "systemone", "base_url": "https://x"}, {"id": "x", "protocol": "llm", "base_url": "https://x"},
                    {"id": "x", "protocol": "systemone", "base_url": "ftp://x"}, {"id": "jev", "protocol": "systemone", "base_url": "https://x", "is_new": True}):
            assert (await post("decision_save", **bad)).status_code == 400, bad
        assert (await post("decision_set_default", id="yeni")).json()["result"]["default"] == "yeni"
        r = await post("decision_delete", id="yeni")                           # varsayılan silinince kalan etkin modele düşer
        assert r.json()["result"]["default"] == "jev"
        data = yaml.safe_load(cfg.read_text(encoding="utf-8"))
        assert [m["id"] for m in data["decision_models"]] == ["jev"] and data["decision_default"] == "jev"
        jev.answers = {"duygu": {"type": "choice", "choice": "olumsuz", "probabilities": {"olumlu": 0.02, "olumsuz": 0.95, "notr": 0.03}, "confidence": 0.93}}
        r = (await post("decision_test", id="jev")).json()["result"]
        assert r["ok"] and r["calibrated"]
        # son model silinince bölümler dosyadan kalkar
        await post("decision_delete", id="jev")
        data = yaml.safe_load(cfg.read_text(encoding="utf-8"))
        assert "decision_models" not in data and "decision_default" not in data and data["llm"]


async def test_admin_only(dapp):
    root, _, _ = dapp
    await root.services["auth"].create_user("mehmet", "parola1234", "user")
    async with client(root) as c:
        await c.post("/auth/login", json={"username": "mehmet", "password": "parola1234"})
        for m, args in [("decision_list", {}), ("decision_save", {"id": "z", "protocol": "systemone", "base_url": "https://x"}), ("decision_test", {"id": "jev"})]:
            assert (await c.post(f"/api/rpc/models/{m}", headers=H, json={"args": args})).status_code == 403, m


async def test_decide_tool_and_skill_seeded(dapp):
    root, jev, llm = dapp
    user = await root.services["auth"].create_user("ayse", "parola1234", "user")
    args = {"state": "kaynak: gov.tr", "questions": [{"name": "resmi", "kind": "predicate", "instructions": "Resmî mi?"}]}
    llm.script = [call("decide", **args), text("tamam")]
    agent = await root.services["agents"].create(user["id"], origin="web", mode="auto")
    skills = root.services["skills"]
    assert skills.store.get(user["id"], "jev-decisions") is not None                  # ajan açılınca skill kullanıcıya eklendi
    await agent.run("kaynağı değerlendir", timeout=10)
    results = [e for e in agent.session.events if e["type"] == "tool/result"]
    out = json.loads(results[0]["data"]["content"])
    assert out["model"] == "jev" and out["answers"]["resmi"]["value"] is True
    skills.store.delete(user["id"], "jev-decisions")                                  # silerse geri gelmez
    await root.services["agents"].create(user["id"], origin="web", mode="auto")
    assert skills.store.get(user["id"], "jev-decisions") is None
