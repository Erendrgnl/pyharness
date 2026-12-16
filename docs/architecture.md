# Mimari

PyHarness'ta her şey bir eklentidir: ajan döngüsü, araçlar, izinler, web arayüzü, zamanlayıcı. Çekirdek yalnızca eklentileri yükler, servisleri bağlar ve geri alınabilir kayıtları (effect) yönetir.



```text
harness/
├── core/            context.py  servisler, inject çözümlemesi, geri alınabilir effect'ler
│                    events.py   emit / parallel / serial / waterfall
│                    loader.py   bundle + profil katmanları, canlı reconcile
├── bundles/base.yaml            varsayılan eklenti satırları
├── plugins/         her biri bir eklenti (aşağıda)
├── static/          derlemesiz web arayüzü (index.html, app.js, app.css, projects.css, pages.css, viewers.js, projects.js, pages.js, stage3d.js, theme.js, vendor/)
├── http.py          süreç ömrü boyunca yaşayan ASGI uygulaması
└── app.py, __main__.py
```

**Eklenti kuralları:**

1. Bir eklenti `inject` içindeki servislerin hepsi hazır olduğunda başlar; yükleme sırası yoktur.
2. Bir servis kaydedilince onu bekleyenler kendiliğinden başlar (zincirleme).
3. Bir servis kaldırılmadan önce ona bağlı eklentiler durdurulur ve bekleme durumuna döner.
4. Her kayıt (`ctx.provide`, `ctx.on`, `add_tool`, rota, arka plan görevi) bir effect'tir; eklenti
   durunca ters sırada geri alınır. Kapatma ve yeniden açma bu sayede kod gerektirmez.

**Katman sırası** (sonraki kazanır): `bundles` listesi → `profile.yaml` içindeki `overrides` → `--patch` dosyaları.

**Varsayılan eklentiler** (`bundles/base.yaml`):

| Eklenti | Servis | Korunan |
|---|---|---|
| db, auth, sessions, llm, tools, system_prompt, workspace, agents, approval, shell | `ctx.db`, `ctx.auth`, `ctx.sessions`, `ctx.llm`, `ctx.tools`, `ctx.system_prompt`, `ctx.workspace`, `ctx.agents`, `ctx.approval`, `ctx.shell` + `ctx.sandbox` | evet |
| gateway, web_ui, plugin_manager | `ctx.gateway`, `ctx.plugin_manager` | evet |
| access | `ctx.access` | evet |
| public_api, claudecode, tool_fs, tool_shell, subagent, scheduler, skills, mcp, … | `ctx.subagents`, `ctx.scheduler`, `ctx.skills`, … | hayır |

**Kancalar** (eklentilerin döngüye müdahale noktaları):

| Event | Mod | Kullanım |
|---|---|---|
| `agent/pre-step` | waterfall | gelen mesajları kabul et / değiştir / reddet |
| `llm/request` | waterfall | model isteğinin gövdesini değiştir |
| `tools/pre-execute` | waterfall | izin politikası: `{"kind": "allow"}` ya da `{"kind": "deny", "reason": ...}` |
| `tools/execute` | waterfall | yürütmeyi sar (zaman aşımı, metrik) |
| `tools/post-execute` | waterfall | sonucu dönüştür |
| `agent/turn-stopping` | serial | `{"continue": "mesaj"}` dönerse yeni tur başlar |
| `session/event`, `agent/stream`, `agent/status`, `tools/result` | emit | gözlem |

**Oturum günlüğü** append-only'dir (`sessions/<id>.jsonl`). Modelin her isteği bu günlükten
türetilir (`Session.derive_messages`); sistem prompt'u da değiştiğinde günlüğe yazılır.

## Ayrıca bakın

- [Eklenti yazmak](plugins.md) — kendi eklentinizi ekleyin
- [Geliştirme](development.md) — test ve proje düzeni
