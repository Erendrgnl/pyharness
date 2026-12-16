# PyHarness

**Sürüm 1.0** · Türkçe · [English](README.en.md) · Apache-2.0

Python 3.12 ile yazılmış, **eklenti tabanlı, web arayüzlü, çok kullanıcılı bir ajan sunucusu.** Bir modele (OpenAI uyumlu servis, OpenAI Responses ya da yerel Claude Code CLI)
araçlar, izinler, alt ajanlar, projeler ve canlı izleme ekler. Ön uç derleme adımı ve CDN gerektirmez; internete kapalı ortamlarda yalnızca pip paketleriyle kurulur.

![PyHarness ana ekranı](docs/images/home.png)

## Öne çıkanlar

- **Ajan döngüsü:** model ↔ araç döngüsü, canlı akış (metin ve akıl yürütme), iptal, çalışırken yönlendirme. Araçlar: `bash`, dosya okuma/yazma/düzenleme, arama, web arama, MCP, skill'ler.
- **İzin modları ve onay kartları:** *Tam yetki · Sor · Salt okunur*, oturum bazında. Çalışma dizini dışına erişim yalnızca onayla ve yalnızca o oturum için. İsteğe bağlı OS sandbox (bubblewrap / Seatbelt).
- **Çok kullanıcılı:** roller, ayrı oturumlar ve çalışma dizinleri, kullanıcıya özel MCP sunucuları ve skill'ler.
- **Modeller:** `/chat/completions`, OpenAI `/responses` ve **Claude Code CLI**; oturum bazında akıl yürütme düzeyi; yönetici arayüzünden sağlayıcı yönetimi.
- **Alt ajanlar ve Projeler:** paralel alt ajanlar, tanımlı profiller, orkestratörlü projeler (3B görev sahnesi, token sayacı).
- **İzleme:** her model ve araç çağrısı için zaman çizelgesi, token, ilk token süresi, onay kararı ve modele giden tam istek.
- **Zamanlanmış görevler, dış API ve CLI:** cron ya da tek seferlik görevler; `/v1` API'si; `python -m harness claude`.
- **Zengin sohbet:** Markdown, renkli kod ve diff, mermaid, görsel/video; pdf, docx, pptx, xlsx, html görüntüleyiciler.
- **Türkçe / İngilizce:** arayüz, komut satırı ve üretilen ayar dosyası iki dilde ([Dil desteği](docs/i18n.md)).
- **Her şey bir eklenti:** eklentiler ve bundle'lar canlı açılıp kapanır; kendi eklentinizi pip paketi olarak ekleyin.

| | |
|---|---|
| ![Sohbet](docs/images/chat-rich-1.png) | ![Onay kartı](docs/images/approval.png) |
| ![Alt ajanlar](docs/images/subagents-chat.png) | ![Projeler](docs/images/project-running.png) |

## Hızlı başlangıç

```bash
git clone <depo-adresi> pyharness && cd pyharness
python3.12 -m venv .venv
.venv/bin/pip install -r requirements.txt

.venv/bin/python -m harness --data ./data init     # veri dizini + ilk yönetici
# ./data/config.yaml içinde model servisini tanımlayın (llm.providers), anahtarı ortam değişkeniyle verin:
export HARNESS_LLM_API_KEY='...'
.venv/bin/python -m harness --data ./data serve    # http://127.0.0.1:8700
```

Gerçek bir model olmadan denemek için: `python scripts/mock_llm.py --port 8001` ve config'te `base_url: http://127.0.0.1:8001/v1`.
**Windows:** `.venv\Scripts\python` kullanın ve `bash` aracı için Git for Windows kurun; OS sandbox yoktur ([ayrıntı](docs/installation.md#windowsta-çalıştırma)).
Sunucu varsayılan olarak yalnızca `127.0.0.1`'e bağlanır; ağa açmadan önce [Güvenlik](docs/security.md#ağa-açarken) sayfasını okuyun.

Claude Code'u model olarak kullanmak için config'e şunu ekleyin ve menüden `claudecode/sonnet` seçin ([ayrıntı](docs/claude-code.md)):

```yaml
llm:
  providers:
    - id: claudecode
      api: claudecode
      models: [default, sonnet, opus, haiku]
```

## Dokümantasyon

| Başlarken | Modeller | Ajanlar |
|---|---|---|
| [Kurulum](docs/installation.md) | [Modeller ve sağlayıcılar](docs/models.md) | [Alt ajanlar ve izleme](docs/subagents.md) |
| [Yapılandırma](docs/configuration.md) | [Claude Code sağlayıcısı](docs/claude-code.md) | [Projeler](docs/projects.md) |
| [Web arayüzü](docs/web-ui.md) · [Dil desteği](docs/i18n.md) | [Bağlam sıkıştırma](docs/context-compression.md) | [Zamanlanmış görevler](docs/scheduler.md) |

| Araçlar ve içerik | İzin ve güvenlik | Entegrasyon ve geliştirme |
|---|---|---|
| [MCP sunucuları](docs/mcp.md) | [İzinler ve erişim](docs/permissions.md) | [Dış API ve komut satırı](docs/api.md) |
| [Skill'ler](docs/skills.md) | [Güvenlik](docs/security.md) | [Mimari](docs/architecture.md) · [Eklenti yazmak](docs/plugins.md) |
| [Web arama](docs/web-search.md) · [Dosyalar](docs/files.md) | [SECURITY.md](SECURITY.md) | [Geliştirme](docs/development.md) · [CONTRIBUTING.md](CONTRIBUTING.md) |

Tüm sayfaların dizini: [docs/README.md](docs/README.md).

## Testler

```bash
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest -q
```

## Güvenlik özeti

PyHarness ajanlara komut çalıştırma ve dosya yazma yetkisi verir. Varsayılanlar temkinlidir (yerel dinleme, "Sor" modu, yol koruması), ama **gerçek bir sınır için OS sandbox'ı
(`sandbox.mode: auto`) ve ayrı bir sistem kullanıcısı gerekir**. Claude Code sağlayıcısı harness sandbox'ının dışında çalışır. Ayrıntı: [docs/security.md](docs/security.md).

## Lisans

[Apache License 2.0](LICENSE). Üçüncü taraf ön uç kütüphaneleri için bkz. [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
