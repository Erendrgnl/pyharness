# Katkı rehberi

Katkılarınız için teşekkürler. Küçük düzeltmeler için doğrudan pull request açabilirsiniz; büyük değişikliklerde önce bir issue ile tartışmak zaman kazandırır.

## Geliştirme ortamı

```bash
python3.12 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest -q          # ağ ve gerçek model gerekmez
```

Arayüz derleme gerektirmez: `harness/static/` altındaki dosyalar doğrudan sunulur. JS dosyalarını `node --check dosya.js` ile denetleyebilirsiniz.
Model olmadan denemek için `python scripts/mock_llm.py --port 8001`.

## Kurallar

- **Test:** davranış değişikliği ya da hata düzeltmesi bir test içermeli (`tests/`; sahte model için `tests/fake_llm.py`). Tüm testler geçmeli.
- **Eklenti ruhu:** yeni özellik mümkünse `harness/plugins/` altında bir eklenti olsun; çekirdeğe (`harness/core/`) dokunmak için gerekçe yazın ([mimari](docs/architecture.md)).
- **Güvenlik:** izin, yol sınırı, sandbox ve kimlik doğrulama kodunu değiştiren PR'larda tehdit modelini ve eklenen testleri açıklayın. Korunan eklentilerin arayüzden kapatılamaması kuralı bozulmamalı.
- **Sırlar:** gerçek anahtar, parola, kullanıcı verisi ya da özel adres commit'lemeyin; testlerde sahte değerler kullanın.
- **Çeviri:** arayüze ya da kullanıcıya görünen sunucu mesajına yeni Türkçe metin yazdıysanız İngilizcesini `harness/static/i18n/en.js` dosyasına ekleyin ([Dil desteği](docs/i18n.md#metin-eklemek)); komut satırı metinleri `harness/i18n.py` içindedir.
- **Dokümantasyon:** kullanıcıya görünen değişiklikler `docs/` altındaki ilgili sayfayı ve [CHANGELOG.md](CHANGELOG.md) dosyasını güncellemeli. Dil Türkçedir; kod tanımlayıcıları İngilizce/Türkçe karışık olabilir, mevcut dosyadaki üslubu izleyin.
- **Arayüz:** görünür bir değişiklik yaptıysanız ilgili `docs/images/` ekran görüntüsünü yenileyin ([nasıl](docs/development.md#ekran-görüntüleri)); görüntülerde gerçek kullanıcı adı, yol ya da anahtar olmamalı.
- **Bağımlılık:** çalışma zamanı bağımlılıkları küçük tutulur (`requirements.txt`). Yeni bağımlılık için gerekçe yazın; internete kapalı kurulum (wheelhouse) bozulmamalı.

## Pull request

1. Dalınızı `main`'den açın, değişiklikleri küçük ve odaklı tutun.
2. `python -m pytest -q` yeşil olsun.
3. Açıklamada *neyi*, *neden* değiştirdiğinizi ve nasıl denediğinizi yazın.
