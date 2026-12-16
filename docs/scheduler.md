# Zamanlanmış görevler

Cron ifadesiyle ya da tek seferlik zamanlanan görevler, belirli bir saat diliminde bir ajan oturumu başlatır. Arayüzden ya da ajanın `schedule_create` aracıyla tanımlanır.

![Zamanlanmış görevler: kartlarda sıradaki çalışma ve son durum](images/page-schedules.png)
*Zamanlanmış görevler: kartlarda sıradaki çalışma ve son durum*

## Tanım

| Alan | Anlamı |
|---|---|
| `name`, `prompt` | Görevin adı ve ajana verilen talimat |
| `cron` | 5 alanlı cron ifadesi (`0 9 * * 1-5` → hafta içi 09:00) ya da |
| `run_at` | tek seferlik çalışma zamanı |
| `mode` | `read-only` (varsayılan), `ask`, `auto`. Görevler etkileşimsizdir: `ask` modunda onay gereken araçlar reddedilir |
| `model` | boşsa varsayılan model |
| `reuse_session` | `true`: her çalışma aynı oturuma eklenir; `false`: her seferinde yeni oturum |
| `paths` | görevin okuyabileceği/yazabileceği ek klasörler; tanımlanmazsa yalnızca çalışma dizini |

Saat dilimi `scheduler.timezone` ayarındandır (örn. `Europe/Istanbul`); boşsa sunucunun yerel saati. Kartta sıradaki çalışma geri sayımla görünür,
**Şimdi çalıştır** ile elle tetiklenir. Sunucu yeniden başlarsa zamanlayıcı kaldığı yerden devam eder; bir örnek dışında aynı veri dizinini kullanan başka süreç çalıştırmayın.

Zamanlanmış görevler gözetimsizdir: yol koruması yalnızca görevde tanımlı klasörlerde `bash`'e izin verir, `request_access` reddedilir. Ayrıntı: [İzinler](permissions.md#yol-sınırı-bir-ajan-yalnızca-kendisine-tanımlı-köklere-erişir).

## Ayrıca bakın

- [İzinler](permissions.md) — gözetimsiz oturumlar
- [Yapılandırma](configuration.md) — `scheduler` ayarı
