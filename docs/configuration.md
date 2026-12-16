# Yapılandırma

PyHarness'ın ayarları **veri dizinindeki** iki dosyadadır: `config.yaml` (sunucu, modeller, ajan, sandbox, API anahtarları) ve `profile.yaml` (hangi eklentiler
açık, eklenti ayarları). Veri dizini `--data DİZİN` ya da `$HARNESS_DATA` ile seçilir (varsayılan `./data`). `python -m harness init` ikisini de örnek içerikle oluşturur.

## Veri dizini

```text
<veri>/                       0700
├── config.yaml               0600  sunucu, modeller, ajan, sandbox, API anahtarları
├── profile.yaml                    bundle seçimi ve eklenti ayarları
├── harness.db                      SQLite: kullanıcılar, oturum üst bilgisi, projeler, zamanlanmış görevler
├── secret.key                0600  oturum çerezlerini imzalar
├── sessions/<id>.jsonl             append-only oturum günlüğü (modelin gördüğü her şey)
├── workspaces/u<kullanıcı_id>/     kullanıcının çalışma dizini (ajan dosya araçlarının kökü)
├── skills_users/<kullanıcı_id>/    kullanıcının skill'leri (ajan dosya araçları buraya yazamaz)
├── mcp_users/<kullanıcı_id>.json   kullanıcının MCP sunucuları ve token'ları (0600)
└── builtin_skills.json             otomatik eklenen skill'lerin kimin için eklendiği
```

Yedeklemek için sunucuyu durdurup dizini kopyalamak yeterlidir (SQLite WAL dosyaları `-wal`/`-shm` dahil). Bu dizin **sır içerir**; sürüm denetimine koymayın.

## `config.yaml`

Üretilen varsayılan dosya (`harness/settings.py` içindeki `DEFAULT_CONFIG`) aşağıdaki bölümlerin hepsini yorumlarıyla içerir. Eksik alanlar varsayılan değerini alır.
`api_keys` ve model sağlayıcıları çalışırken değiştirilebilir (bkz. aşağıdaki not); diğer bölümler için sunucuyu yeniden başlatın.

### `server`

| Alan | Varsayılan | Anlamı |
|---|---|---|
| `host` | `127.0.0.1` | Dinlenen adres. Ağa açmak için `0.0.0.0` ve [güvenlik önerileri](security.md#ağa-açarken) |
| `port` | `8700` | Dinlenen port |
| `trusted_hosts` | `[]` | Tarayıcının kullandığı `Host` değerleri (DNS rebinding koruması); boşsa her Host kabul edilir. `127.0.0.1`/`localhost` her zaman geçer |
| `secure_cookies` | `false` | HTTPS arkasındaysa `true` |
| `session_days` | `7` | Tarayıcı oturumunun ömrü |

### `llm`

```yaml
llm:
  providers:
    - id: local                      # küçük harf, rakam, - _ (model referansı: local/my-model)
      api: chat                      # chat | responses | claudecode
      base_url: http://127.0.0.1:8000/v1
      api_key_env: HARNESS_LLM_API_KEY   # ortam değişkeni (api_key'e üstündür); ya da api_key: sk-...
      models: [my-model]
  default: local/my-model
```

| Sağlayıcı alanı | Varsayılan | Anlamı |
|---|---|---|
| `id`, `models` | — | Ad ve model adları |
| `api` | `chat` | `chat` (`/chat/completions`), `responses` (OpenAI `/responses`), `claudecode` (yerel CLI) |
| `base_url` | `""` | Servis adresi (`claudecode` için gerekmez) |
| `api_key`, `api_key_env` | — | Anahtar ya da okunacağı ortam değişkeni; ortam değişkeni önceliklidir |
| `verify` | `true` | TLS doğrulaması; `false` ya da CA dosyası yolu |
| `timeout` | `600` | İstek zaman aşımı (sn) |
| `extra_headers`, `extra_body` | `{}` | Her isteğe eklenen başlıklar / gövde alanları (`temperature`, `reasoning_effort` …) |
| `max_tokens` | — | Yanıt üst sınırı |
| `context_windows` | `{}` | `{model: token}`; [otomatik sıkıştırma](context-compression.md) bunu kullanır |
| `reasoning_summary` | — | `api: responses` iken akıl yürütme özeti (`auto`/`concise`/`detailed`) |
| `cli_command`, `cli_args`, `cli_env`, `allow_bypass`, `restricted`, `bridge_url` | — | Yalnızca `api: claudecode`; bkz. [Claude Code](claude-code.md) |

Model yönetimi sayfasından yapılan sağlayıcı değişiklikleri `config.yaml`'a yazılır ve yeniden başlatmadan geçerli olur.

### `decision_models` ve `decision_default`

Karar modelleri (`protocol: systemone | decisions`, `base_url`, `path`, `model`, `api_key`/`api_key_env`, `timeout_s`). Bkz. [Modeller](models.md#karar-modelleri).

### `agent`

| Alan | Varsayılan | Anlamı |
|---|---|---|
| `max_steps` | `50` | Bir turdaki en fazla model adımı |
| `default_mode` | `ask` | Yeni oturumların izin modu: `auto` · `ask` · `read-only` |
| `approval_timeout_s` | `900` | Onay kartının yanıtsız kalma süresi; dolunca reddedilir |
| `persona` | Türkçe kısa bir talimat | Sistem prompt'unun başındaki kişilik/talimat |
| `max_subagent_depth` | `2` | İç içe alt ajan derinliği |
| `auto_compress`, `compress_at`, `keep_recent_turns`, `compress_model` | `true`, `0.9`, `3`, — | [Bağlam sıkıştırma](context-compression.md) |

### `workspace`, `sandbox`, `scheduler`

| Alan | Varsayılan | Anlamı |
|---|---|---|
| `workspace.root` | `<veri>/workspaces` | Çalışma dizinlerinin kökü |
| `workspace.per_user` | `true` | Her kullanıcıya ayrı dizin |
| `workspace.grantable_roots` | `[]` | Dışarıya erişim izni yalnızca bu kökler altında verilebilir; boşsa her yer (sistem dizinleri ve veri dizini hariç) |
| `sandbox.mode` | `none` | `none` · `auto` · `bwrap` (Linux) · `seatbelt` (macOS). Bkz. [İzinler](permissions.md) |
| `sandbox.allow_network` | `false` | Sandbox açıkken `bash` ağ erişimi |
| `sandbox.extra_read_paths` | `[]` | Komutların okuyabileceği ek sistem yolları (örn. `/opt/anaconda3`) |
| `sandbox.path_guard` | `true` | Sandbox yokken komut metni çalışmadan önce denetlenir (yedek koruma) |
| `sandbox.allow_unconfined_unattended` | `false` | Sandbox ve path_guard yokken gözetimsiz oturumlara kısıtsız `bash` (önerilmez) |
| `scheduler.timezone` | sunucu saati | Cron için IANA saat dilimi |

### `api_keys`

Dış `/v1` API anahtarları. `python -m harness apikey new ADI --user KULLANICI --mode read-only` bir anahtar üretir ve eklenecek satırları yazar
(dosyaya anahtarın SHA-256 özeti girer). Bu bölümdeki değişiklikler dosya değişince yeniden başlatmadan okunur. Ayrıntı: [Dış API](api.md).

## `profile.yaml`

```yaml
bundles: [base]            # yüklenecek bundle'lar (kurulu pip paketlerinin bundle'ları dahil)
overrides:                 # bundle satırlarını id ile değiştir
  - id: mcp
    config:
      allow_stdio: false
  - id: uploads
    disabled: true         # eklentiyi kapat
```

Katman sırası (sonraki kazanır): `bundles` → `overrides` → `serve --patch dosya.yaml`. Eklentiler **Eklentiler** sayfasından da açılıp kapatılır; bu `overrides`'a yazılır.
`profile.yaml` herkesçe okunabilir kabul edilir: sır koymayın.

| Eklenti | Ayar | Varsayılan |
|---|---|---|
| `mcp` | `allow_stdio`, `allowed_hosts`, `max_servers_per_user`, `stdio_allow_network`, `stdio_require_sandbox`, `sandbox_stdio` | [MCP](mcp.md) |
| `web-search` | `classify`, `decision_model`, `tavily_api_key_env`, `tavily_depth`, `proxy`, `max_results`, `fit`, `domains` | [Web arama](web-search.md) |
| `uploads` | `max_mb` (25), `user_quota_mb` (1024), `subdir` (`uploads`) | [Dosyalar](files.md) |
| `downloads` | `max_mb` (200) | [Dosyalar](files.md) |
| `projects` | `task_timeout_s` (1800), `max_tasks` (40), `max_parallel_limit` (8) | [Projeler](projects.md) |
| `skills` | `max_skills_per_user` (100), `max_listed` (50) | [Skill'ler](skills.md) |

## Ortam değişkenleri

| Değişken | Kullanım |
|---|---|
| `HARNESS_DATA` | Veri dizini (`--data` verilmezse) |
| `HARNESS_LANG` | Komut satırı ve `init` ile üretilen dosyaların dili: `tr` ya da `en` (yoksa `LANG` / `LC_ALL`, o da yoksa `en`); bkz. [Dil desteği](i18n.md) |
| `HARNESS_ADMIN_USER`, `HARNESS_ADMIN_PASSWORD` | `init` ve `user add` komutlarını etkileşimsiz çalıştırır |
| `HARNESS_LLM_API_KEY` | Varsayılan config'in `api_key_env` olarak okuduğu model anahtarı (ad serbesttir) |
| `TAVILY_API_KEY` | `web_search` anahtarı (yalnızca ortam değişkeniyle verilir) |
| `HARNESS_URL`, `HARNESS_API_KEY`, `HARNESS_CLAUDE_MODEL` | `python -m harness claude` istemcisi |

## Komut satırı

```text
python -m harness init                       veri dizini + ilk yönetici
python -m harness serve [--patch dosya.yaml] sunucuyu başlat
python -m harness user add ADI [--admin]     kullanıcı ekle
python -m harness user passwd ADI            parola değiştir
python -m harness plugins                    eklenti ağacını göster
python -m harness apikey new ADI --user KULLANICI [--mode read-only|ask|auto]
python -m harness claude "istek" [seçenekler]  çalışan sunucudaki Claude Code'a istek at (bkz. api.md)
```

`--data` ve `-v` (ayrıntılı günlük) her alt komutta kullanılabilir. Kurulu pakette `harness` komutu da vardır.
