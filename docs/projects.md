# Projeler

Bir orkestratör ajan işi görevlere böler, alt ajanlar bağımlılık sırasına göre paralel çalışır. Sahne, görev panosu ve token sayacı canlı güncellenir.

![Çalışan proje: üç görev bitti, biri çalışıyor, biri bekliyor](images/project-running.png)
*Çalışan proje: üç görev bitti, biri çalışıyor, biri bekliyor*

![Tamamlanan proje](images/project-done.png)
*Tamamlanan proje*

![Proje listesi](images/projects-list.png)
*Proje listesi*



Sol menüdeki **Projeler** sayfasında bir proje oluşturur, ne yapılacağını ve hangi ajanların çağrılacağını istemle anlatırsın.
Proje başlayınca bir **orkestratör** oturumu açılır. Orkestratör işi kendisi yapmaz; yalnızca okuma araçlarını ve üç proje aracını görür:

| Araç | Ne yapar |
|---|---|
| `project_plan` | Görevleri tanımlar: anahtar, başlık, eksiksiz açıklama, ajan (tanımlı alt ajan ya da genel), `depends_on` |
| `project_run` | Bekleyen görevleri bağımlılık sırasıyla, `max_parallel` sınırıyla **paralel** çalıştırır; hepsi bitince sonuçları döndürür |
| `project_finish` | Nihai raporu yazıp projeyi bitirir |

Orkestratör sonuçları değerlendirip yeni görev ekleyebilir ve `project_run`'ı tekrar çağırabilir. Her görev kendi alt ajan oturumunda çalışır,
bağımlı olduğu görevlerin sonuçları istemine eklenir. Bağımlılıklar döngü ve bilinmeyen anahtar için doğrulanır; hatalar orkestratöre geri döner.
Bir görev başarısız olursa ona bağlı görevler *atlandı* olur ve proje *kısmen tamamlandı* kapanır.

**Proje sayfası**
- **3B sahne** (three.js, yerel): solda orkestratör, sağa doğru bağımlılık katmanları. Küp rengi ajanı, parlaklığı durumu gösterir:
  bekleyen koyu, çalışan parlak ve nefes alır, biten yeşil işaretli, hatalı kırmızı titrer. Yaylarda paketler akar, token harcandıkça küpten
  parçacıklar yükselir ve `+N` yüzer. Sürükle: döndür, tekerlek: yakınlaştır, küpe tıkla: görev ayrıntısı. WebGL yoksa sayfa 3B olmadan çalışır.
- **KPI şeridi:** token (girdi/çıktı, canlı sayaç, sparkline, ajanlara göre dağılım), aktif ajan, görev ilerlemesi, süre ve token/sn.
  Token, her model çağrısının `usage` değerlerinin toplamıdır (her adımda yeniden gönderilen bağlam dahil).
- **Sekmeler:** Görev panosu (bekliyor / çalışıyor / tamamlandı / sorunlu), Akış (olay zaman çizelgesi ve orkestratör notları),
  Ajanlar (kim hangi görevi yaptı, token), Rapor.
- **Yönlendirme:** proje çalışırken orkestratöre not gönderilebilir; bir sonraki adımda dikkate alır. **Durdur** bütün ajanları iptal eder.
- İzin modu `auto`, `ask` ya da `read-only`. `ask` modunda onay kartları proje sayfasında çıkar. Görev ajanları kullanıcının çalışma dizininde ve
  `projeler/<proje-id>/` altında çalışır. Sunucu yeniden başlarsa çalışan projeler *başarısız* işaretlenir.
- Orkestratör oturumları sol menüdeki sohbet listesinde görünmez; sayfadaki bağlantılardan açılır.

Ayarlar (`profile.yaml` → `overrides`, eklenti `projects`): `task_timeout_s` (1800), `max_tasks` (40), `max_parallel_limit` (8).
Veri: `projects`, `project_tasks`, `project_events` tabloları (SQLite). RPC: `projects.list/get/task/create/start/cancel/delete/message`.

## Ayrıca bakın

- [Alt ajanlar](subagents.md) — profiller ve izleme
