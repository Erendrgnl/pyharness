# Geliştirme

## Ortam ve testler

```bash
python3.12 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest -q
```

Testler sahte bir model servisi (`tests/fake_llm.py`) ve sahte bir MCP sunucusuyla (`tests/fake_mcp_server.py`) çalışır; ağ ve gerçek model gerekmez. Kapsam: ajan döngüsü, onay akışı,
iptal, klasör erişimi (onay seçenekleri, sembolik bağlantı kaçışı, korunan dizinler), alt ajanlar ve profiller, zamanlayıcı ve saat dilimi, canlı eklenti aç/kapa, İzleme verisi,
giriş/CSRF, config'teki API anahtarlarıyla dış API, MCP (OAuth dahil), skill'ler, bağlam sıkıştırma, Responses ve Claude Code adaptörleri (sahte `claude` ile).

Gerçek Claude Code ile elle deneme: `claude` kurulu ve girişli olmalı; config'e `api: claudecode` sağlayıcısı ekleyip model menüsünden seçin.

## Proje düzeni

```text
harness/            sunucu paketi (çekirdek, eklentiler, statik arayüz)
  plugins/          her dosya bir eklenti (gateway, agents, llm, claudecode, mcp, skills, …)
  builtin_skills/   kullanıcıya otomatik eklenen skill'ler (claude-code)
  static/           derlemesiz web arayüzü; vendor/ hazır paketlenmiş kütüphaneler
docs/               bu dokümantasyon (images/ ekran görüntüleri)
deploy/             systemd birimi örneği
examples/           örnek eklenti paketi (harness-hello)
frontend/           vendor/ kütüphanelerini yeniden üreten betik (yalnızca geliştirmede, Node gerekir)
scripts/            mock_llm.py: gerçek model olmadan deneme
tests/              pytest
```

## Yeni arayüz metni eklemek

Arayüzde ya da sunucu hata mesajında yeni bir Türkçe metin yazdığınızda İngilizcesini de ekleyin: [Dil desteği → Metin eklemek](i18n.md#metin-eklemek). `tests/test_i18n.py` tablodaki yer tutucuların korunduğunu denetler.

## Ön uç kütüphaneleri

`harness/static/vendor/` altındaki kütüphaneler (highlight.js, marked, mermaid, three.js, docx-preview, pptx-preview, SheetJS) hazır paketlenmiştir; çalışma zamanında Node, CDN
ya da internet gerekmez. Yeniden üretmek için `frontend/build.sh` (yalnızca geliştirme makinesinde). Lisansları ilgili paketlerin kendi lisansıdır.

## Ekran görüntüleri

`docs/images/` altındaki görüntüler `scripts/mock_llm.py` ile çalışan bir demo ortamından alınmıştır (gerçek anahtar, kullanıcı verisi ya da yol içermez). Arayüzü değiştirince
yenilemek için: demo veri dizini oluşturup sahte modeli ve sunucuyu başlatın, başsız Chrome ile ilgili sayfaları açıp ekran görüntüsü alın.

## Bilinen sınırlar

- Araç çağrıları bir adım içinde sırayla çalışır; paralellik `spawn_agents` ve Projeler ile sağlanır.
- Zamanlanmış görevler tek süreç içindedir; aynı veri dizininde birden fazla PyHarness örneği çalıştırmayın.
- Arka plan iş (uzun süren sunucu süreçleri) desteği yok; `bash` aracı en fazla 30 dakika bekler.
- `sandbox.mode: bwrap` yolu geliştirmede yalnızca birim testleriyle doğrulandı (geliştirme makinesi macOS); Linux'ta canlı doğrulama gerekir.
- Claude Code sağlayıcısında harness araçları (`web_search`, MCP, skill) kullanılamaz ve Claude Code'un araçları harness sandbox'ının dışındadır ([ayrıntı](claude-code.md)).
- Responses adaptörü akıl yürütme öğelerini turlar arasında taşımaz.

## Katkı

Katkı rehberi için depo kökündeki [CONTRIBUTING.md](../CONTRIBUTING.md) dosyasına bakın.
