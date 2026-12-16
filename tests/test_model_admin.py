"""Model yönetimi: sağlayıcı ekleme/silme, config.yaml'a yazma, canlı yeniden yükleme, anahtarın sızmaması."""
from __future__ import annotations

import stat

import pytest
import yaml
from conftest import CONFIG, POSIX_PERMS


async def rpc(app, user, method, **kw):
    root, _ = app
    return await root.services["gateway"].namespaces["models"][method].fn(user, **kw)


@pytest.mark.asyncio
async def test_add_edit_delete_provider_persists_and_reloads(app, user):
    root, _ = app
    cfg = root.data_dir / "config.yaml"
    assert root.services["model_admin"]
    r = await rpc(app, user, "save_provider", id="openai", base_url="https://api.openai.com/v1", models=["gpt-x", "gpt-y"], api_key="sk-secret-1234567", is_new=True)
    assert {p["id"] for p in r["providers"]} == {"fake", "openai"}
    assert "sk-secret" not in str(r) and [p for p in r["providers"] if p["id"] == "openai"][0]["key_hint"] == "…4567"
    assert {m["ref"] for m in root.services["llm"].models()} >= {"openai/gpt-x", "openai/gpt-y", "fake/m1"}
    data = yaml.safe_load(cfg.read_text(encoding="utf-8"))                      # diskte, ve geri kalan bölümler korunmuş
    assert [p["id"] for p in data["llm"]["providers"]] == ["fake", "openai"]
    assert data["llm"]["default"] == "fake/m1" and data["api_keys"] and data["scheduler"]["timezone"] == "Europe/Istanbul"
    assert not POSIX_PERMS or stat.S_IMODE(cfg.stat().st_mode) == 0o600
    # düzenleme: anahtar verilmezse korunur
    await rpc(app, user, "save_provider", id="openai", base_url="https://api.openai.com/v1", models=["gpt-x"])
    assert yaml.safe_load(cfg.read_text(encoding="utf-8"))["llm"]["providers"][1]["api_key"] == "sk-secret-1234567"
    await rpc(app, user, "set_default", ref="openai/gpt-x")
    assert yaml.safe_load(cfg.read_text(encoding="utf-8"))["llm"]["default"] == "openai/gpt-x"
    # varsayılanın sağlayıcısı silinince varsayılan kalan modele düşer
    r = await rpc(app, user, "delete_provider", id="openai")
    assert r["default"] == "fake/m1" and [p["id"] for p in r["providers"]] == ["fake"]
    assert yaml.safe_load(cfg.read_text(encoding="utf-8"))["llm"]["default"] == "fake/m1"


@pytest.mark.asyncio
async def test_validation(app, user):
    for bad in ({"id": "A/b", "base_url": "https://x/v1", "models": ["m"]}, {"id": "ok", "base_url": "ftp://x", "models": ["m"]},
                {"id": "ok", "base_url": "https://x/v1", "models": []}, {"id": "fake", "base_url": "https://x/v1", "models": ["m"], "is_new": True}):
        with pytest.raises(ValueError):
            await rpc(app, user, "save_provider", **bad)


@pytest.mark.asyncio
async def test_writes_even_when_llm_is_last_section_or_missing(tmp_path):
    from harness.plugins.model_admin import write_llm_section
    from harness.settings import Settings
    p = tmp_path / "c.yaml"
    p.write_text("server: {port: 1}\n", encoding="utf-8")
    s = Settings.model_validate({"llm": {"providers": [{"id": "a", "base_url": "http://x/v1", "models": ["m"]}], "default": "a/m"}})
    write_llm_section(p, s.llm)
    assert yaml.safe_load(p.read_text(encoding="utf-8"))["llm"]["default"] == "a/m"
    assert yaml.safe_load(p.read_text(encoding="utf-8"))["server"]["port"] == 1


@pytest.mark.asyncio
async def test_claudecode_and_responses_providers_via_admin(app, user):
    root, _ = app
    cfg = root.data_dir / "config.yaml"
    # Claude Code: adres gerekmez, api alanı yazılır ve düzenlemede korunur
    r = await rpc(app, user, "save_provider", id="claudecode", base_url="", models=["sonnet"], api="claudecode", is_new=True)
    row = next(p for p in r["providers"] if p["id"] == "claudecode")
    assert row["api"] == "claudecode" and row["base_url"] == "" and row["key_set"] is False
    await rpc(app, user, "save_provider", id="claudecode", base_url="", models=["sonnet", "opus"])
    saved = next(p for p in yaml.safe_load(cfg.read_text(encoding="utf-8"))["llm"]["providers"] if p["id"] == "claudecode")
    assert saved["api"] == "claudecode" and saved["models"] == ["sonnet", "opus"]
    # diğer türlerde adres hâlâ zorunlu
    with pytest.raises(ValueError, match="http"):
        await rpc(app, user, "save_provider", id="oa", base_url="", models=["m"], api="responses", is_new=True)
    with pytest.raises(ValueError, match="API türü"):
        await rpc(app, user, "save_provider", id="oa", base_url="https://x/v1", models=["m"], api="nope", is_new=True)
    r = await rpc(app, user, "save_provider", id="oa", base_url="https://api.openai.com/v1", models=["m"], api="responses", is_new=True)
    assert next(p for p in r["providers"] if p["id"] == "oa")["api"] == "responses"
