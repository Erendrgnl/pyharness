# Kurulum

PyHarness Python 3.12 ve birkaç saf-Python paketiyle çalışır. Ön uç derleme adımı, Node ya da CDN gerektirmez; internete kapalı ortamlarda wheelhouse ile kurulabilir.

## Python ortamı ve bağımlılıklar

### A) İç ağda pip aynası varsa

```bash
python3.12 -m venv .venv
.venv/bin/pip install -r requirements.txt      # pip.conf / PIP_INDEX_URL ile aynanızdan
```

Ya da paketi kurarak `harness` komutunu edinin: `.venv/bin/pip install .`
(bunun için aynada `setuptools` da olmalı).

### B) Ayna yoksa: wheelhouse

İnternete açık bir makinede, hedefle aynı mimari ve Python sürümü için:

```bash
pip download -r requirements.txt -d wheelhouse \
    --python-version 3.12 --only-binary=:all: --platform manylinux2014_x86_64
```

`wheelhouse/` klasörünü kapalı ortama taşıyıp:

```bash
.venv/bin/pip install --no-index --find-links wheelhouse -r requirements.txt
```

## İlk çalıştırma

```bash
# 1) Veri dizini + ilk yönetici
.venv/bin/python -m harness --data /var/lib/pyharness init

# 2) Model servisini tanımla: /var/lib/pyharness/config.yaml
#    llm.providers[0].base_url  → örn. http://llm.example.internal:8000/v1
#    llm.providers[0].models    → servisin model adları
#    llm.default                → "provider_id/model"
#    (ayrıntılar: configuration.md, models.md)

# 3) Anahtarı ortam değişkeniyle ver ve başlat
export HARNESS_LLM_API_KEY='...'
.venv/bin/python -m harness --data /var/lib/pyharness serve
```

Tarayıcıdan `http://127.0.0.1:8700` adresine girin. Üretilen `config.yaml` sunucuyu yalnızca yerel makineye açar (`host: 127.0.0.1`); ağa açmak için bkz. [Güvenlik](security.md#ağa-açarken). Kalıcı çalıştırma için `deploy/pyharness.service` örneğine bakın.

### Model servisi olmadan deneme

`python scripts/mock_llm.py --port 8001` komutu OpenAI uyumlu sahte bir model başlatır; config'te `base_url: http://127.0.0.1:8001/v1` yapın. Sahte model `!bash ls`, `!yaz a.txt içerik`, `!alt görev1 | görev2`, `!uzman <alt-ajan> görev`, `!oku /mutlak/yol`, `!görev 0 9 * * * özetle`, `!demo` komutlarını araç çağrısına ya da zengin yanıta çevirir; `!uzun` uzun bir yanıt akıtır. Proje orkestratörünü de taklit eder. Bu sayfadaki ekran görüntüleri böyle bir demo ortamından alınmıştır.


## systemd ile çalıştırma

`deploy/pyharness.service` örnek bir birimdir. Ayrı ve yetkisiz bir sistem kullanıcısı (`harness`) oluşturun, veri dizinini ona verin
ve model anahtarını `/etc/pyharness/env` dosyasına (`chmod 600`) yazın:

```bash
sudo useradd --system --home /var/lib/pyharness --shell /usr/sbin/nologin harness
sudo install -d -o harness -g harness -m 700 /var/lib/pyharness
sudo install -d -m 755 /etc/pyharness && echo 'HARNESS_LLM_API_KEY=...' | sudo tee /etc/pyharness/env >/dev/null && sudo chmod 600 /etc/pyharness/env
sudo cp deploy/pyharness.service /etc/systemd/system/ && sudo systemctl daemon-reload && sudo systemctl enable --now pyharness
journalctl -u pyharness -f
```

## Windows'ta çalıştırma

PyHarness Windows 10/11'de de çalışır. Gerekenler:

- **Python 3.12+** (`winget install -e --id Python.Python.3.12`)
- **Git for Windows** (`winget install -e --id Git.Git`): `bash` aracı Git Bash ile çalışır. `C:\Windows\System32\bash.exe`
  WSL başlatıcısıdır ve kullanılmaz. Git başka bir klasördeyse `HARNESS_BASH` ortam değişkenine `bash.exe`'nin tam yolunu verin.
  Git Bash yoksa sunucu yine çalışır, yalnızca `bash` aracı açık bir hata döndürür.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt

# 1) Veri dizini + ilk yönetici
.\.venv\Scripts\python -m harness --data C:\pyharness-data init

# 2) config.yaml'ı düzenleyin (yukarıdaki gibi), anahtarı verip başlatın
$env:HARNESS_LLM_API_KEY = '...'
.\.venv\Scripts\python -m harness --data C:\pyharness-data serve
```

Windows'a özgü notlar:

- **Sandbox yok.** `bwrap`/`sandbox-exec`'in Windows karşılığı olmadığından `sandbox.mode: auto` Windows'ta `none` olur.
  `bash` komutları yalnızca yol korumasıyla (`path_guard`) denetlenir. Bu koruma `C:\…`, `C:/…`, `/c/…` ve UNC yollarını
  tanır; `cmd`, `powershell` ve `wsl` gibi iç içe kabukları reddeder. Ancak bir güvenlik sınırı değildir (bkz.
  [İzinler](permissions.md)). Gözetimsiz ajanlar için gerçek bir sınır gerekiyorsa PyHarness'ı WSL2 içinde `bwrap` ile çalıştırın.
- **Dosya izinleri.** `chmod 600/700` Windows'ta etkisizdir. Veri dizinini yalnızca hizmet hesabının okuyabileceği bir yere
  koyun, ör. `icacls C:\pyharness-data /inheritance:r /grant:r "%USERNAME%:(OI)(CI)F"`.
- **Claude Code / MCP.** `claude`, `npx` gibi `.cmd` komutları PATH'te kendiliğinden bulunur.
- **Kalıcı çalıştırma.** systemd yerine [NSSM](https://nssm.cc/) ya da Görev Zamanlayıcı kullanılabilir, ör.
  `nssm install PyHarness C:\pyharness\.venv\Scripts\python.exe -m harness --data C:\pyharness-data serve`.
  Durdurma için Ctrl+C / Ctrl+Break desteklenir.
- **Sembolik bağlantılar.** Testlerin bir kısmı sembolik bağlantı kurar. Geliştirici Modu kapalıysa klasör bağlantıları
  junction ile kurulur, dosya bağlantısı isteyen birkaç test atlanır.

## Güncelleme

1. Yeni sürümü aynı sanal ortama kurun (`pip install -U .` ya da wheelhouse ile `--no-index --find-links`).
2. Sunucuyu yeniden başlatın. Veritabanı şeması açılışta kendiliğinden güncellenir (eksik sütunlar eklenir).
3. Veri dizinini (`config.yaml`, `harness.db`, `sessions/`, `skills_users/`, `mcp_users/`) güncellemeden önce yedekleyin; bkz. [Yapılandırma](configuration.md#veri-dizini).

## Ayrıca bakın

- [Yapılandırma](configuration.md) — `config.yaml`, `profile.yaml`, veri dizini
- [Modeller](models.md) — model sağlayıcıları ve notlar
- [Güvenlik](security.md) — ağa açarken dikkat edilecekler
