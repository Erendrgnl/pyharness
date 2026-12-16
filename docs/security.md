# Güvenlik

PyHarness ajanlara komut çalıştırma ve dosya yazma yetkisi verir. Bu sayfa güvenlik modelini, varsayılanları ve ağa açarken yapılması gerekenleri özetler. Bir güvenlik açığı bulduysanız [SECURITY.md](../SECURITY.md) dosyasındaki yönergeyi izleyin.

## Güvenlik notları

- **OS sandbox varsayılan olarak kapalıdır** (`sandbox.mode: none`); bunun yerine `bash` komutları çalışmadan önce yol koruması (`path_guard`) tarafından denetlenir (bkz. [Yol sınırı](permissions.md#yol-sınırı-bir-ajan-yalnızca-kendisine-tanımlı-köklere-erişir); yedek korumadır, güvenlik sınırı değildir). Gerçek sınır için `mode: auto` yapın: Linux'ta
  `bubblewrap` (`apt install bubblewrap`), macOS'ta yerleşik `sandbox-exec` kullanılır. İkisi de yoksa komutlar kısıtsız
  çalışır ve gözetimsiz oturumlar `bash` kullanamaz. `sandbox.mode: none` ile sınır kapatılabilir (önerilmez).
  **Windows'ta OS sandbox yoktur**: tek koruma `path_guard`'dır. Gerçek sınır gerekiyorsa WSL2 içinde `bwrap` ile çalıştırın
  (bkz. [Kurulum](installation.md#windowsta-çalıştırma)).
- Harness'ı ayrı, yetkisiz bir sistem kullanıcısıyla çalıştırın; veri dizini `0700` oluşturulur.
- Model API anahtarını `config.yaml` yerine `api_key_env` ile verin. Alt süreçlerin ortamından
  `*API_KEY*` ve `HARNESS_*` değişkenleri silinir.
- HTTPS arkasında çalışıyorsanız `server.secure_cookies: true`, ve `server.trusted_hosts`'a
  tarayıcının kullandığı adresi yazın (DNS rebinding koruması).
- Tarayıcı oturumu `HttpOnly` + `SameSite=Strict` çerezle, RPC istekleri ek bir CSRF başlığıyla,
  WebSocket bağlantısı Origin kontrolüyle korunur. Giriş denemeleri IP başına sınırlanır.
- Eklenti paketleri sadece sunucuda pip ile kurulur; arayüzden kod kurulamaz. Korunan eklentiler
  (izin sistemi, klasör erişimi, eklenti yöneticisi vb.) arayüzden ve API'den kapatılamaz.

## Ağa açarken

Varsayılan `config.yaml` sunucuyu yalnızca `127.0.0.1`'e bağlar. Başka makinelerden erişim için:

1. Önüne HTTPS sonlandıran bir ters vekil koyun (nginx, Caddy…) ve WebSocket yükseltmesine (`/ws`) izin verin.
2. `server.host`'u vekilin eriştiği arayüze çevirin (vekil aynı makinedeyse `127.0.0.1` kalabilir).
3. `server.secure_cookies: true` ve `server.trusted_hosts: ["harness.sirketiniz.com"]` verin (DNS rebinding koruması).
4. İlk yönetici parolasını güçlü seçin; kullanılmayan kullanıcıları silin. Giriş denemeleri IP başına sınırlanır ama vekil arkasında gerçek istemci IP'si görünmeyebilir.
5. `sandbox.mode: auto` ile işletim sistemi sandbox'ını açın (Linux'ta `bubblewrap` kurulu olmalı) ve `allow_network: false` bırakın.
6. API anahtarlarını `api_key_env` ile ortam değişkeninden verin; `config.yaml` ve `secret.key` dosyalarının izinlerini `0600` tutun.

## Güvenlik denetim listesi

| Konu | Nerede | Not |
|---|---|---|
| Çerez ve CSRF | `gateway` | `HttpOnly`, `SameSite=Strict`, durum değiştiren isteklerde `X-Harness: 1` |
| WebSocket | `gateway` | Origin == Host kontrolü |
| Veri dizini | `app.py` | `0700`; `config.yaml` ve token dosyaları `0600` |
| Alt süreç ortamı | `shell` | `*API_KEY*` ve `HARNESS_*` değişkenleri `bash` ortamından silinir (Claude Code sağlayıcısı hariç: CLI süreci ortamı devralır) |
| Yol sınırı | `pathguard`, `shell` | Sandbox yoksa yedek koruma; gerçek sınır sandbox'tır |
| `web_fetch` | `web_search` | Yalnızca genel internet adresleri, yönlendirmelerde yeniden doğrulama |
| Yüklenen/üretilen HTML | `files` | `Content-Security-Policy: sandbox`, indirmeler `attachment` + `nosniff` |

## Ayrıca bakın

- [İzinler](permissions.md) — izin modları ve klasör erişimi
- [MCP](mcp.md) — stdio sandbox
- [Claude Code](claude-code.md) — harness sandbox'ı dışındaki araçlar
