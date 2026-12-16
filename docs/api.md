# Dış API ve komut satırı

Başka sistemler PyHarness'ı `/v1` uç noktalarıyla çağırabilir; `python -m harness claude` komutu da aynı API'nin hazır bir istemcisidir.

## Dış API

Anahtarlar `config.yaml` içindeki `api_keys` listesinde tanımlanır. Anahtar üretmek için:

```bash
python -m harness --data /var/lib/pyharness apikey new ci-pipeline --user alice --mode read-only
```

Komut anahtarı bir kez gösterir ve config'e yapıştırılacak satırları yazar. Dosyaya anahtarın
kendisi değil SHA-256 özeti girer (`key_sha256`); isterseniz `key_env` ile bir ortam değişkenini
de gösterebilirsiniz. Bu bölümdeki değişiklikler yeniden başlatmadan geçerli olur.

```yaml
api_keys:
  - name: ci-pipeline
    user: alice          # anahtar bu harness kullanıcısı adına çalışır
    mode: read-only     # en geniş izin modu: read-only | ask | auto
    key_sha256: 3f1c...
```

Her anahtarın bir izin modu vardır ve istek bundan daha geniş yetki isteyemez. API oturumları
etkileşimsizdir: "Sor" modunda onay gerektiren araçlar reddedilir, çalışma dizini dışına erişilemez.

```bash
# Çalıştır ve bitmesini bekle
curl -s http://SUNUCU:8700/v1/runs -H "Authorization: Bearer hk_..." \
  -H "Content-Type: application/json" -d '{"prompt": "README.md dosyasını özetle"}'
# → {"session_id": "...", "status": "stop", "output": "...", "error": null}

# Aynı oturumda devam
-d '{"prompt": "şimdi testleri çalıştır", "session_id": "..."}'

# Kuyruğa al, bekleme (202) / canlı akış (SSE)
-d '{"prompt": "...", "wait": false}'
-d '{"prompt": "...", "stream": true}'   # event: session | delta | event | end
```

| Uç nokta | Açıklama |
|---|---|
| `GET /v1/models` | Tanımlı modeller |
| `POST /v1/runs` | `prompt`, `session_id?`, `model?`, `mode?`, `effort?`, `wait` (true), `timeout` (600), `stream` (false) |
| `GET /v1/sessions` | Oturumlar |
| `GET /v1/sessions/{id}?since=N` | Meta, son yanıt ve N'inci olaydan sonraki olaylar |
| `POST /v1/sessions/{id}/messages` | Kuyruğa mesaj ekle (beklemez) |
| `POST /v1/sessions/{id}/cancel` | Çalışan turu durdur |

## `python -m harness claude`

Çalışan sunucudaki Claude Code sağlayıcısına terminalden istek atar (`POST /v1/runs`, SSE). Cevap **stdout**'a akar; araç ve düşünce satırları
**stderr**'e, oturum kimliği en sonda stderr'e yazılır.

```bash
export HARNESS_URL=http://127.0.0.1:8700 HARNESS_API_KEY=hk_...
python -m harness claude "README'yi özetle"                              # varsayılan model claudecode/sonnet
python -m harness claude --mode auto --effort high "testleri düzelt"
git diff | python -m harness claude --stdin --mode read-only "bu değişikliği incele"
python -m harness claude --session <oturum_id> "devam et"
python -m harness claude --json "TODO yorumlarını listele" > sonuc.json   # akış yok, tek JSON
```

| Seçenek | Varsayılan | Anlamı |
|---|---|---|
| `PROMPT` | boşsa ya da `-` ise stdin | İstek metni |
| `--stdin` | kapalı | Prompt argümanı varsa stdin içeriğini de sonuna ekler |
| `--url` | `$HARNESS_URL` ya da `http://127.0.0.1:8700` | Sunucu adresi |
| `--key` | `$HARNESS_API_KEY` | API anahtarı (komut satırı `ps`'te görünür; ortam değişkeni önerilir) |
| `--model` | `$HARNESS_CLAUDE_MODEL` ya da `claudecode/sonnet` | Herhangi bir model referansı |
| `--mode` | anahtarın modu | `read-only`, `ask`, `auto`; anahtarın modunu aşamaz |
| `--effort` | sağlayıcı varsayılanı | `low`, `medium`, `high`, `xhigh`, `max` (yeni oturumlarda) |
| `--session` | yeni oturum | Var olan oturuma devam |
| `--timeout` | 900 | Sunucunun turu bekleyeceği saniye |
| `--quiet` | kapalı | Araç/düşünce satırlarını yazma |
| `--json` | kapalı | Akış yerine son sonucu JSON olarak yaz |

Çıkış kodu: `0` başarılı, `1` hata ya da iptal, `2` kullanım hatası (anahtar/prompt yok), `3` bağlantı, HTTP ya da yetki hatası.
API oturumları etkileşimsizdir: `ask` modunda onay gereken işlemler reddedilir.

## Ayrıca bakın

- [Claude Code sağlayıcısı](claude-code.md) — CLI ile Claude Code'a istek atma
- [Yapılandırma](configuration.md) — `api_keys` alanı
- [Güvenlik](security.md) — anahtarların saklanması
