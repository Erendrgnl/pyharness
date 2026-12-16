"""Çeviri tablolarının tutarlılığı: yer tutucular korunmalı, boş çeviri olmamalı."""
import json
import re
from pathlib import Path

from harness import i18n

STATIC = Path(__file__).resolve().parent.parent / "harness" / "static"
PH = re.compile(r"\{\d\}")


def _web_table() -> dict[str, str]:
    text = (STATIC / "i18n" / "en.js").read_text(encoding="utf-8")
    body = text[text.index("export default ") + len("export default "):].rstrip().rstrip(";")
    return json.loads(body)


def test_web_table_placeholders_match():
    table = _web_table()
    assert len(table) > 500
    for tr, en in table.items():
        assert en.strip(), f"boş çeviri: {tr!r}"
        assert sorted(PH.findall(tr)) == sorted(PH.findall(en)), f"yer tutucular uyuşmuyor: {tr!r} → {en!r}"


def test_web_table_has_no_turkish_leftovers_in_english():
    table = _web_table()
    leftovers = [en for en in table.values() if re.search(r"[ğüşıöçĞÜŞİÖÇ]", en)]
    # kaynak dildeki özel adlar dışında İngilizce metinde Türkçe karakter olmamalı
    assert [x for x in leftovers if "Türkçe" not in x] == []


def test_cli_table_placeholders_match():
    for tr, en in i18n.EN.items():
        assert sorted(re.findall(r"\{\d\}|%s|%d", tr)) == sorted(re.findall(r"\{\d\}|%s|%d", en)), tr


def test_translate_helper(monkeypatch):
    monkeypatch.setattr(i18n, "LANG", "en")
    assert i18n._("kullanıcı yok") == "no such user"
    assert i18n._("Veri dizini: {0}", "/x") == "Data directory: /x"
    assert i18n._("tabloda olmayan metin") == "tabloda olmayan metin"
    monkeypatch.setattr(i18n, "LANG", "tr")
    assert i18n._("kullanıcı yok") == "kullanıcı yok"


def test_detect_language(monkeypatch):
    for var in ("HARNESS_LANG", "LC_ALL", "LC_MESSAGES", "LANG"):
        monkeypatch.delenv(var, raising=False)
    assert i18n.detect() == "en"
    monkeypatch.setenv("LANG", "tr_TR.UTF-8")
    assert i18n.detect() == "tr"
    monkeypatch.setenv("HARNESS_LANG", "en")
    assert i18n.detect() == "en"
