"""Otomatik bağlam sıkıştırma: eşik, özet, rolling, güvenli kesim, acil durum, hata ile yeniden deneme, günlük bütünlüğü."""
from __future__ import annotations

import pytest
import yaml
from fake_llm import call, text
from harness.app import build
from harness.plugins.compress import chunks_of, choose_cut, is_context_error, render
from harness.plugins.llm import LLMError
from harness.plugins.sessions import SUMMARY_PREFIX
from harness.settings import AgentSettings

from conftest import CONFIG

SUMMARIZER = "bağlam sıkıştırıcısın"


class Script:
    """Ajan çağrılarına 'cevap', özetleyici çağrılarına özet döner; prompt_tokens kontrol edilir."""

    def __init__(self):
        self.tokens = 10
        self.summary = "ÖZET-1"
        self.summarizer: list[dict] = []
        self.fail_summarizer = False
        self.agent_calls: list[dict] = []

    def __call__(self, body):
        if SUMMARIZER in body["messages"][0]["content"]:
            self.summarizer.append(body)
            if self.fail_summarizer:
                return {"status": 500, "error": "özetleyici bozuk"}
            return text(self.summary)
        self.agent_calls.append(body)
        return {**text("cevap"), "prompt_tokens": self.tokens}


async def make_app(tmp_path, fake_llm, window=1000, **agent):
    data = tmp_path / "data"
    data.mkdir(parents=True)
    cfg = yaml.safe_load(CONFIG)
    if window:
        cfg["llm"]["providers"][0]["context_windows"] = {"m1": window}
    cfg["agent"].update(agent)
    (data / "config.yaml").write_text(yaml.safe_dump(cfg), encoding="utf-8")
    root, _ = await build(data, extra_services={"llm_transport": fake_llm.transport})
    user = await root.services["auth"].create_user("ayse", "parola1234", "user")
    return root, user


@pytest.fixture
def script(fake_llm):
    s = Script()
    fake_llm.script = [s] * 400
    return s


async def chat(agent, n):
    for i in range(1, n + 1):
        await agent.run(f"soru {i}", timeout=10)


def compress_events(agent):
    return [e for e in agent.session.events if e["type"] == "context/compress"]


def assert_valid(msgs):
    """Her tool mesajından önce, kimliğini içeren asistan araç çağrısı olmalı; ilk mesaj tool olamaz."""
    seen = set()
    for m in msgs:
        if m["role"] == "assistant":
            seen |= {c["id"] for c in m.get("tool_calls") or []}
        if m["role"] == "tool":
            assert m["tool_call_id"] in seen, "yetim araç sonucu"


async def test_no_compress_below_threshold_or_without_window(tmp_path, fake_llm, script):
    root, user = await make_app(tmp_path, fake_llm, window=100_000)
    try:
        a = await root.services["agents"].create(user["id"], mode="auto")
        script.tokens = 5000
        await chat(a, 6)
        assert not compress_events(a)
    finally:
        await root.dispose()
    root, user = await make_app(tmp_path / "b", fake_llm, window=None)       # pencere tanımsız
    try:
        a = await root.services["agents"].create(user["id"], mode="auto")
        script.tokens = 10**9
        await chat(a, 6)
        assert not compress_events(a) and not script.summarizer
    finally:
        await root.dispose()


async def test_threshold_summarizes_old_turns_keeps_last_three_and_log_intact(tmp_path, fake_llm, script):
    root, user = await make_app(tmp_path, fake_llm)                            # pencere 1000, eşik 0.9 → 900
    try:
        a = await root.services["agents"].create(user["id"], mode="auto")
        await chat(a, 4)
        assert not compress_events(a)
        script.tokens = 950
        await a.run("soru 5", timeout=10)                                      # bu yanıt eşiği aştığını bildirir
        assert not compress_events(a)                                          # (usage bir istek gecikmeli gelir)
        await a.run("soru 6", timeout=10)                                      # bu turun ilk isteğinden önce sıkıştırılır
        evs = compress_events(a)
        assert len(evs) == 1
        d = evs[0]["data"]
        assert d["reason"] == "eşik" and d["kept_turns"] == 3 and d["summary"] == "ÖZET-1" and d["passes"] == 1
        turn_starts = [i for i, e in enumerate(a.session.events) if e["type"] == "turn/start"]
        assert d["upto"] == turn_starts[3]                                     # 6 tur: 4., 5., 6. aynen kalır
        # özetleyici eski turları gördü, son üçünü görmedi
        sent = script.summarizer[0]["messages"][1]["content"]
        assert "KULLANICI: soru 1" in sent and "KULLANICI: soru 3" in sent and "soru 4" not in sent
        # modele giden istek: sistem + özet + son 3 tur
        req = script.agent_calls[-1]["messages"]
        assert req[0]["role"] == "system" and req[1]["content"] == SUMMARY_PREFIX + "ÖZET-1"
        users = [m["content"] for m in req if m["role"] == "user"][1:]
        assert users == ["soru 4", "soru 5", "soru 6"]
        # günlük hiç değişmedi: eski mesajların hepsi hâlâ olay olarak duruyor
        logged = [e["data"]["content"] for e in a.session.events if e["type"] == "user/message"]
        assert logged == [f"soru {i}" for i in range(1, 7)]
        assert_valid(a.session.derive_messages())
        # İzleme: sıkıştırmadan önceki olaya kadar türetilen görünüm sıkıştırılmamış
        before = a.session.derive_messages(upto=evs[0]["seq"])
        assert [m["content"] for m in before if m["role"] == "user"][0] == "soru 1"
    finally:
        await root.dispose()


async def test_chat_screen_gets_no_summary_text(tmp_path, fake_llm, script):
    root, user = await make_app(tmp_path, fake_llm)
    try:
        a = await root.services["agents"].create(user["id"], mode="auto")
        await chat(a, 4)
        script.tokens = 950
        await a.run("soru 5", timeout=10)
        await a.run("soru 6", timeout=10)
        ev = compress_events(a)[0]
        slim = a.session.slim(ev["seq"])[0]
        assert "summary" not in slim["data"] and slim["data"]["tokens_before"] > 0 and slim["data"]["upto"] == ev["data"]["upto"]
        assert ev["data"]["summary"] == "ÖZET-1"                               # günlükte durur
    finally:
        await root.dispose()


async def test_rolling_summary_merges_previous(tmp_path, fake_llm, script):
    root, user = await make_app(tmp_path, fake_llm)
    try:
        a = await root.services["agents"].create(user["id"], mode="auto")
        await chat(a, 3)
        script.tokens = 950
        await a.run("soru 4", timeout=10)
        await a.run("soru 5", timeout=10)                                      # 1. sıkıştırma
        script.summary = "ÖZET-2"
        await a.run("soru 6", timeout=10)                                      # tahmin yine yüksek → 2. sıkıştırma
        await a.run("soru 7", timeout=10)
        evs = compress_events(a)
        assert len(evs) >= 2 and evs[1]["data"]["upto"] > evs[0]["data"]["upto"]
        second_input = script.summarizer[1]["messages"][1]["content"]
        assert "## Önceki özet\nÖZET-1" in second_input                        # eski özet yeni parçayla birleşti
        req = script.agent_calls[-1]["messages"]
        assert req[1]["content"].endswith(evs[-1]["data"]["summary"]) and sum("özeti" in str(m["content"]) for m in req) == 1
        assert_valid(a.session.derive_messages())
    finally:
        await root.dispose()


async def test_cut_never_splits_tool_call_from_result(tmp_path, fake_llm, script):
    root, user = await make_app(tmp_path, fake_llm)
    try:
        a = await root.services["agents"].create(user["id"], mode="auto")
        steps = []
        for i in range(1, 7):                                                   # her tur: araç çağrısı + cevap
            steps += [call("list_dir", path="."), text(f"tur {i} bitti")]
        queue = list(steps)

        def respond(body):
            if SUMMARIZER in body["messages"][0]["content"]:
                return text("ÖZET")
            return {**queue.pop(0), "prompt_tokens": 950}
        fake_llm.script = [respond] * 100
        for i in range(1, 7):
            await a.run(f"görev {i}", timeout=10)
        evs = compress_events(a)
        assert evs
        for e in evs:
            assert a.session.events[e["data"]["upto"]]["type"] in ("turn/start", "assistant/message")
        assert_valid(a.session.derive_messages())
    finally:
        await root.dispose()


async def test_emergency_compress_inside_single_long_turn(tmp_path, fake_llm):
    root, user = await make_app(tmp_path, fake_llm)
    try:
        a = await root.services["agents"].create(user["id"], mode="auto")
        queue = [call("list_dir", path=".") for _ in range(9)] + [text("bitti")]

        def respond(body):
            if SUMMARIZER in body["messages"][0]["content"]:
                return text("ARA ÖZET")
            return {**queue.pop(0), "prompt_tokens": 950}
        fake_llm.script = [respond] * 100
        res = await a.run("uzun iş", timeout=10)
        assert res["status"] == "stop" and res["output"] == "bitti"
        evs = compress_events(a)
        assert evs and evs[0]["data"]["summarized_events"] > 0                  # tek turda bile özetlendi
        assert len(evs) <= 3                                                    # her adımda sıkıştırma döngüsü yok
        assert_valid(a.session.derive_messages())
        assert a.session.derive_messages()[1]["content"].startswith(SUMMARY_PREFIX)
    finally:
        await root.dispose()


async def test_context_error_triggers_compress_and_retry_without_window(tmp_path, fake_llm, script):
    root, user = await make_app(tmp_path, fake_llm, window=None)              # pencere yok: yalnızca hata yolu
    try:
        a = await root.services["agents"].create(user["id"], mode="auto")
        await chat(a, 5)
        queue = [{"status": 400, "error": "This model's maximum context length is 8192 tokens"}]

        def respond(body):
            if SUMMARIZER in body["messages"][0]["content"]:
                return text("HATA SONRASI ÖZET")
            return queue.pop(0) if queue else text("toparlandı")
        fake_llm.script = [respond] * 20
        res = await a.run("soru 6", timeout=10)
        assert res["status"] == "stop" and res["output"] == "toparlandı"
        d = compress_events(a)[0]["data"]
        assert d["reason"] == "hata" and d["summary"] == "HATA SONRASI ÖZET"
        assert not [e for e in a.session.events if e["type"] == "error"]
    finally:
        await root.dispose()


async def test_unrelated_llm_errors_are_not_retried(tmp_path, fake_llm, script):
    root, user = await make_app(tmp_path, fake_llm, window=None)
    try:
        a = await root.services["agents"].create(user["id"], mode="auto")
        await chat(a, 5)
        fake_llm.script = [{"status": 400, "error": "invalid request: bad tool schema"}]
        res = await a.run("soru 6", timeout=10)
        assert res["status"] == "error" and not compress_events(a)
    finally:
        await root.dispose()


async def test_disabled_never_compresses_and_error_surfaces(tmp_path, fake_llm, script):
    root, user = await make_app(tmp_path, fake_llm, auto_compress=False)
    try:
        a = await root.services["agents"].create(user["id"], mode="auto")
        script.tokens = 10**6
        await chat(a, 6)
        assert not compress_events(a) and not script.summarizer
        fake_llm.script = [{"status": 400, "error": "maximum context length exceeded"}]
        res = await a.run("soru 7", timeout=10)
        assert res["status"] == "error"
    finally:
        await root.dispose()


async def test_summarizer_failure_does_not_block_and_is_not_retried_every_step(tmp_path, fake_llm, script):
    root, user = await make_app(tmp_path, fake_llm)
    try:
        a = await root.services["agents"].create(user["id"], mode="auto")
        await chat(a, 3)
        script.tokens, script.fail_summarizer = 950, True
        await a.run("soru 4", timeout=10)
        res = await a.run("soru 5", timeout=10)                                  # özet denenir ve başarısız olur
        assert res["status"] == "stop" and res["output"] == "cevap" and not compress_events(a)   # tur yine tamamlandı
        calls = len(script.summarizer)
        assert calls > 0
        await a.run("soru 6", timeout=10)
        assert len(script.summarizer) == calls                                   # bekleme süresinde yeniden denenmez
    finally:
        await root.dispose()


async def test_compress_model_setting_is_used(tmp_path, fake_llm, script):
    root, user = await make_app(tmp_path, fake_llm, compress_model="fake/m2")
    try:
        a = await root.services["agents"].create(user["id"], mode="auto")
        await chat(a, 3)
        script.tokens = 950
        await a.run("soru 4", timeout=10)
        await a.run("soru 5", timeout=10)
        assert script.summarizer[0]["model"] == "m2" and compress_events(a)[0]["data"]["model"] == "fake/m2"
        assert script.agent_calls[-1]["model"] == "m1"
    finally:
        await root.dispose()


async def test_survives_restart_via_log(tmp_path, fake_llm, script):
    root, user = await make_app(tmp_path, fake_llm)
    try:
        a = await root.services["agents"].create(user["id"], mode="auto")
        await chat(a, 4)
        script.tokens = 950
        await a.run("soru 5", timeout=10)
        await a.run("soru 6", timeout=10)
        assert compress_events(a)
        expected = a.session.derive_messages()
        from harness.plugins.sessions import Session
        reloaded = Session(dict(a.session.meta), a.session.path)               # diskteki günlükten sıfırdan yükle
        assert len(reloaded.events) == len(a.session.events)
        assert reloaded.derive_messages() == expected                         # aynı model görünümü
    finally:
        await root.dispose()


# ---------------------------------------------------------------- birim
def ev(t, **d):
    return {"type": t, "data": d}


def test_choose_cut_rules():
    turn = lambda: [ev("turn/start"), ev("user/message", content="u"), ev("assistant/message", content="a")]
    events = [e for _ in range(5) for e in turn()]
    assert choose_cut(events, 0, 3) == 6                                         # 5 tur, son 3 kalır → 3. turun başı
    assert choose_cut(events[:9], 0, 3) is None                                  # 3 tur: özetlenecek şey yok
    assert choose_cut(events, 6, 3) is None                                      # zaten özetlenmiş kısımdan sonrası yetmez
    one_turn = [ev("turn/start"), ev("user/message", content="u")] + [ev("assistant/message", content="a")] * 6
    cut = choose_cut(one_turn, 0, 3)
    assert cut is not None and one_turn[cut]["type"] == "assistant/message"      # acil durum: tur içi
    assert choose_cut([ev("turn/start"), ev("user/message", content="u"), ev("assistant/message")], 0, 3) is None


def test_render_truncates_long_results_and_names_tools():
    big = "A" * 3000 + "ORTA" * 2000 + "SON-HATA"
    msgs = [{"role": "assistant", "content": "bakıyorum", "tool_calls": [{"id": "c1", "type": "function",
             "function": {"name": "bash", "arguments": '{"command":"make"}'}}]},
            {"role": "tool", "tool_call_id": "c1", "content": big}]
    out = "\n".join(render(msgs, {}))
    assert "araç çağrısı: bash" in out and "ARAÇ SONUCU (bash)" in out
    assert out.count("A") >= 2500 and "SON-HATA" in out and "karakter atlandı" in out and len(out) < 6000


def test_chunks_respect_budget_and_keep_order():
    items = [f"{i}" * 100 for i in range(10)]
    chunks = chunks_of(items, 350)
    assert [x for c in chunks for x in c] == items and all(sum(map(len, c)) <= 350 or len(c) == 1 for c in chunks)
    assert chunks_of(["x" * 1000], 100) == [["x" * 1000]]                        # tek büyük parça bölünmez


@pytest.mark.parametrize("status,msg,expected", [
    (400, "This model's maximum context length is 8192 tokens", True),
    (400, "context_length_exceeded", True), (413, "prompt is too long", True),
    (400, "invalid tool schema", False), (500, "maximum context length", False), (None, "context length", False)])
def test_is_context_error(status, msg, expected):
    assert is_context_error(LLMError(msg, status)) is expected


def test_settings_defaults_and_validation():
    s = AgentSettings()
    assert s.auto_compress is True and s.compress_at == 0.9 and s.keep_recent_turns == 3 and s.compress_model is None
    with pytest.raises(ValueError):
        AgentSettings(compress_at=1.5)
    with pytest.raises(ValueError):
        AgentSettings(keep_recent_turns=0)
