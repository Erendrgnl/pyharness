# Güvenlik politikası

## Açık bildirimi

Bir güvenlik açığı bulduysanız **herkese açık issue açmayın.** GitHub'ın *Private vulnerability reporting* özelliğiyle (depo → *Security* → *Report a vulnerability*) özel olarak bildirin.
Bildirimde etkilenen sürümü, yeniden üretme adımlarını ve etkiyi yazın. Bildirim alındığında yanıt verilir, düzeltme yayınlanana kadar ayrıntılar gizli tutulur.

## Kapsam ve güvenlik modeli

PyHarness ajanlara komut çalıştırma ve dosya yazma yetkisi verir. Güvenlik sınırları ve bilinen sınırlamalar [docs/security.md](docs/security.md) ile
[docs/permissions.md](docs/permissions.md) sayfalarında anlatılır. Özellikle:

- `sandbox.mode: none` iken `path_guard` yalnızca yedek korumadır, güvenlik sınırı değildir.
- Claude Code sağlayıcısı harness sandbox'ının dışında çalışır.
- Güvenilmeyen kullanıcılar için `sandbox.mode: auto`, `mcp.allow_stdio: false` ve ayrı bir sistem kullanıcısı önerilir.

Bu sınırlamaların belgelenmiş davranış olduğu durumlarda bildirim yine de değerlidir; ancak "belgelenmiş sınırın aşılması" ile "belgelenmemiş bir kaçış" ayrı ele alınır.

## Sırlar

`config.yaml`, `secret.key`, `harness.db`, `mcp_users/` ve `sessions/` sır ve kullanıcı verisi içerir; depoya eklenmemelidir (`.gitignore` bunları dışlar).
Yanlışlıkla bir anahtar commit'lendiyse anahtarı **hemen iptal edip yenileyin**; geçmişten silmek tek başına yeterli değildir.
