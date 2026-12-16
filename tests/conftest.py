from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
import pytest_asyncio

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fake_llm import FakeLLM  # noqa: E402
from harness.app import build  # noqa: E402

# Windows'ta chmod yalnızca salt okunur bayrağını değiştirir; 0o600/0o700 gibi izin kontrolleri orada anlamsız
POSIX_PERMS = sys.platform != "win32"


def make_link(link: Path, target: Path) -> None:
    """Sembolik bağlantı kurar. Windows'ta yetki yoksa (Geliştirici Modu kapalı) klasör için junction kurar,
    dosya için testi atlar."""
    target_is_dir = Path(target).is_dir()
    try:
        os.symlink(target, link, target_is_directory=target_is_dir)
    except OSError:
        if sys.platform != "win32":
            raise
        if not target_is_dir:
            pytest.skip("Windows: dosya sembolik bağlantısı için Geliştirici Modu ya da yönetici yetkisi gerekir")
        import _winapi
        _winapi.CreateJunction(str(target), str(link))

CONFIG = """
server: {host: 127.0.0.1, port: 0}
llm:
  providers:
    - id: fake
      base_url: http://llm.test/v1
      api_key: test-secret-key
      models: [m1, m2]
  default: fake/m1
agent: {default_mode: auto, max_steps: 10, approval_timeout_s: 5}
sandbox: {mode: none, allow_unconfined_unattended: true}   # testler platformdan bağımsız; sandbox testleri kendi ayarını verir
scheduler: {timezone: Europe/Istanbul}
api_keys:
  - {name: rapor, user: ayse, mode: read-only, key_sha256: "%s"}
  - {name: ci, user: ayse, mode: auto, key_env: TEST_HARNESS_CI_KEY}
"""

import hashlib  # noqa: E402

RO_KEY = "hk_test_readonly_key"
FULL_KEY = "hk_test_full_key"
CONFIG = CONFIG % hashlib.sha256(RO_KEY.encode()).hexdigest()


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("TEST_HARNESS_CI_KEY", FULL_KEY)


@pytest.fixture
def fake_llm() -> FakeLLM:
    return FakeLLM()


@pytest_asyncio.fixture
async def app(tmp_path: Path, fake_llm: FakeLLM):
    data = tmp_path / "data"
    data.mkdir()
    (data / "config.yaml").write_text(CONFIG, encoding="utf-8")
    root, loader = await build(data, extra_services={"llm_transport": fake_llm.transport})
    yield root, loader
    await root.dispose()


@pytest_asyncio.fixture
async def user(app):
    root, _ = app
    return await root.services["auth"].create_user("ayse", "parola1234", "admin")
