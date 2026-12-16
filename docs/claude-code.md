# Claude Code sağlayıcısı

Sunucuda kurulu `claude` CLI'ı model menüsünde **`claudecode/<sonnet|opus|haiku|default>`** olarak seçilebilir. Her tur `claude -p --output-format stream-json` ile çalışır; Claude Code kendi araç döngüsünü yürütür (Bash, Edit, Read, …), PyHarness arayüzü, oturumu, izinleri ve izlemeyi sağlar.

![Ana ekranda model olarak `claudecode/sonnet` ve akıl yürütme düzeyi seçili](images/home-claudecode.png)
*Ana ekranda model olarak `claudecode/sonnet` ve akıl yürütme düzeyi seçili*



## Önkoşullar

- `claude` CLI'ı **sunucu makinesinde** kurulu ve PyHarness'ı çalıştıran işletim sistemi kullanıcısı için erişilebilir olmalı (`claude --version`).
- Sunucunun Anthropic API'sine (ya da Claude Code için yapılandırdığınız ağ geçidine) ağ erişimi olmalı; internete kapalı kurulumlarda bu sağlayıcı çalışmaz.
- Kimlik doğrulama: sağlayıcıda `api_key` / `api_key_env` (CLI'a `ANTHROPIC_API_KEY` olarak verilir) **ya da** sunucu kullanıcısının `claude auth login` girişi.
  Çok kullanıcılı sunucularda tek bir hesabın girişini paylaşmadan önce planınızın kullanım şartlarını kontrol edin; API anahtarı daha güvenli bir varsayılandır.

## Yapılandırma

```yaml
llm:
  providers:
    - id: claudecode
      api: claudecode
      models: [default, sonnet, opus, haiku]
      # api_key_env: ANTHROPIC_API_KEY   # boşsa CLI'ın kendi girişi (claude auth login) kullanılır
      # allow_bypass: false              # true: "Tam yetki" = bypassPermissions
      # restricted: false                # true: claude --restricted (komut araçları kapalı, dosyalar çalışma dizinine kilitli)
      # cli_command / cli_args / cli_env / bridge_url / timeout
```

| Harness modu | Claude Code |
|---|---|
| Salt okunur | yalnızca `Read, Grep, Glob, WebSearch, WebFetch` |
| Sor | normal izin kuralları; her soru web'de onay kartı olur (`--permission-prompt-tool`, `/mcp/claudecode/<jeton>` köprüsü) |
| Tam yetki | `allow_bypass: true` ise `bypassPermissions`, değilse `acceptEdits` + onay kartları |

- Oturum sürekliliği: harness oturum kimliğinden türetilen UUID ile `--session-id` / `--resume`; bağlam sıkıştırma uygulanmaz.
- Yanıt metni ve düşünce canlı akar, araç kullanımı akıl yürütme kutusunda `▸ Bash: ls` satırlarıyla görünür; token ve maliyet İzleme'de.
- Sistem talimatı: her turda Claude Code'un kendi sistem prompt'unun sonuna kısa bir PyHarness ortam notu (web sohbeti,
  `![](yol)` ile satır içi görsel/video, harness araçlarının olmadığı) ve alt ajan profilinin **talimatı** eklenir
  (`--append-system-prompt-file`). Harness'in diğer sistem prompt bölümleri (skill, MCP, `present_file`…) Claude Code'a
  gitmez, çünkü o araçlar orada yoktur. Oturumsuz düz çağrılarda (bağlam özeti vb.) isteğin sistem mesajı kullanılır
  (`--system-prompt-file`).
- Harness araçları (`web_search`, `decide`, MCP, skill) Claude Code'a verilmez. `path_guard` ve harness sandbox'ı Claude Code'un
  kendi araçlarını **kapsamaz**; paylaşımlı sunucuda `allow_bypass: false` ve `restricted: true` önerilir.
- API/CLI/alt ajan oturumları etkileşimsizdir: "Sor"da onay gereken işlem reddedilir.

Terminalden istek atmak için (çalışan sunucu + `/v1` API anahtarı gerekir):

```bash
export HARNESS_URL=http://127.0.0.1:8700 HARNESS_API_KEY=hk_...
python -m harness claude "README'yi özetle"                           # varsayılan model claudecode/sonnet
python -m harness claude --mode auto --effort high "testleri düzelt"
git diff | python -m harness claude --stdin --mode read-only "bu değişikliği incele"
python -m harness claude --session <oturum_id> "devam et"            # --json: tek sonuç, --quiet: araç satırları yok
```

Çıkış kodu: 0 başarılı, 1 hata/iptal, 2 kullanım, 3 bağlantı/yetki.

## Kullanım skill'i

Config'te bir `claudecode` sağlayıcısı varsa kullanıcıya **`claude-code`** adında İngilizce bir skill otomatik eklenir. Skill; zihinsel modeli, kurulumu,
izin modlarını, CLI kullanımını, başka bir modelden Claude Code'a iş devretmeyi, güvenliği ve sorun gidermeyi anlatır. Kaynağı
[`harness/builtin_skills/claude-code/`](../harness/builtin_skills/claude-code/SKILL.md) altındadır (`SKILL.md` ve dört referans dosyası); ajan gerektiğinde
`skill_read` ile okur. Aynı dosyaları Claude Code'un kendi skill dizinine kopyalayarak da kullanabilirsiniz.

## Onay köprüsü nasıl çalışır

"Sor" modunda (ve `allow_bypass` kapalıyken "Tam yetki"de) her tur için tek kullanımlık bir adres açılır: `/mcp/claudecode/<jeton>`. Bu adres `harness` adında bir MCP
sunucusu olarak `--mcp-config` ile Claude Code'a verilir ve `--permission-prompt-tool mcp__harness__approve` ile izin soruları ona yönlendirilir. Köprü soruyu
web arayüzündeki onay kartına çevirir ve kararı Claude Code'a döndürür. Jeton yalnızca tur sürerken geçerlidir ve oturum günlüğüne yazılmaz.
Sunucu `server.trusted_hosts` ile kısıtlıysa `127.0.0.1:<port>` adresini listeye ekleyin ya da sağlayıcıda `bridge_url` verin.

## Ayrıca bakın

- [Dış API ve CLI](api.md) — `python -m harness claude` ayrıntıları
- [İzinler](permissions.md) — onay kartları ve izin modları
- [Güvenlik](security.md) — Claude Code'un harness sandbox'ı dışında olduğu
