# Değişiklik günlüğü

Biçim [Keep a Changelog](https://keepachangelog.com/tr-TR/1.1.0/) ilkelerine yakındır.

## [Yayımlanmadı]

### Eklendi
- **Windows desteği:** sunucu, `bash` aracı (Git Bash), dosya yükleme, Claude Code ve MCP stdio sunucuları Windows'ta
  çalışır. İşletim sistemi farkları `harness/compat.py` içinde; Linux/macOS davranışı değişmedi. `HARNESS_BASH` ile bash
  yolu verilebilir. Bkz. `docs/installation.md#windowsta-çalıştırma`.
- Yol koruması (`path_guard`) Windows yol biçimlerini (`C:\…`, `C:/…`, `/c/…`, UNC) tanır; `cmd`/`powershell`/`wsl`
  gibi iç içe kabukları ve yol içeren Windows ortam değişkenlerini reddeder.
- CI artık Windows'ta da çalışır.

### Düzeltildi
- `write_file`/`edit_file` Windows'ta satır sonlarını CRLF'ye çevirmez.
- `/Users/ornek`'e dayanan dört pathguard testi macOS dışında başarısızdı.
- Alt ajan profili güncellendiğinde açık oturumlar eski talimat, araç listesi ve klasör izinleriyle çalışmayı
  sürdürüyordu; artık profil kaydedilince/silinince bellekteki oturumlar hemen güncellenir (model yalnızca yeni
  oturumlarda değişir; silinen profilin açık oturumları son hâlini korur).
- Claude Code sağlayıcısı sistem talimatını hiç iletmiyordu: profil talimatı ve kısa bir PyHarness ortam notu artık
  `--append-system-prompt-file` ile eklenir; oturumsuz çağrılarda (bağlam özeti) sistem mesajı `--system-prompt-file`
  ile verilir.
- Mesaj kutusuna yazılıp gönderilmemiş metin sohbet/sayfa değiştirince kayboluyordu; artık oturum başına taslak
  olarak tarayıcıda saklanır ve gönderilince silinir.
- Alt ajanlar sayfasındaki **Sohbet aç** genel karşılama ekranını (model seçicili ana sayfa) açıyor, hangi ajanla
  konuşulduğu görünmüyordu ve sohbet profilin modeli yerine varsayılan modelle başlıyordu. Artık karşılama ekranı alt
  ajanın adını ve açıklamasını gösterir, oturum profilde tanımlı modelle açılır.

## [1.0.0] — 2026-12-16

İlk kararlı sürüm. Lisans: Apache-2.0.

### Eklendi
- **Türkçe / İngilizce dil desteği:** web arayüzü (sol altta EN/TR düğmesi, ilk seçim tarayıcı diline göre), sunucu hata mesajları, onay kartları, komut satırı (`HARNESS_LANG`) ve `init` ile üretilen `config.yaml`. Bkz. `docs/i18n.md`.
- `LICENSE` (Apache-2.0) ve `README.en.md`.
- **Akıl yürütme düzeyi seçici:** sohbet başlığında ve ana ekranda oturum bazında `reasoning_effort` (yok, minimal, düşük, orta, yüksek, çok yüksek, azami). Alt ajanlar üst oturumun düzeyini devralır; `/v1/runs` `effort` alanı kabul eder.
- **OpenAI `/responses` desteği:** sağlayıcıda `api: responses`. Araç çağrısı ile `reasoning_effort` birlikte yalnızca bu uç noktada kullanılabilen modeller için. İsteğe bağlı `reasoning_summary`.
- **Claude Code sağlayıcısı:** `api: claudecode`; model menüsünde `claudecode/<model>`. Oturum sürekliliği, canlı akış, izin modlarının Claude Code izin modlarına eşlenmesi ve `--permission-prompt-tool` ile web onay kartları. Yeni `claudecode` eklentisi (onay köprüsü ve skill).
- **`python -m harness claude`:** çalışan sunucudaki Claude Code'a terminalden istek atan istemci (`--stdin`, `--json`, `--session`, `--effort`, …).
- **`claude-code` skill'i (İngilizce):** sağlayıcı yapılandırılınca kullanıcıya otomatik eklenir.
- **Model yönetimi:** sağlayıcı API türü seçimi ve Claude Code kartı; `api` alanı düzenlemede korunur.
- **Dokümantasyon:** tek parça README konulara bölündü (`docs/`), ekran görüntüleri eklendi; `config.example.yaml`, `SECURITY.md`, `CONTRIBUTING.md`, CI iş akışı, `THIRD_PARTY_NOTICES.md`.

### Değişti
- Varsayılan ajan personası İngilizce yazıldı ve "kullanıcının dilinde yanıt ver" der (eskiden sabit Türkçe). Mevcut `config.yaml` dosyalarındaki `agent.persona` değişmez.
- Paket sürümü 1.0.0; `pyproject.toml` açıklaması İngilizce, lisans ve sınıflandırıcılar eklendi.
- Ürün adı her yerde **PyHarness** oldu (arayüz başlığı, giriş ekranı, dokümantasyon, paket açıklaması).
- Üretilen varsayılan `config.yaml` sunucuyu `127.0.0.1`'e bağlar (önceden `0.0.0.0`) ve genel örnek sağlayıcı adlarını kullanır.
- Kurum/ortama özgü örnek adlar (kuruma özgü alan adları) genel örneklerle (`*.example.internal`) değiştirildi.

### Düzeltildi
- `scripts/mock_llm.py`: proje orkestratörü ajan listesini ayrıştırırken sistem isteminin sonraki satırlarını da ajan sayıyordu.
- README'deki "bağlam sıkıştırma yok" ifadesi güncel değildi; kaldırıldı.
