# Alt ajanlar ve izleme

Ana ajan işin bir kısmını paralel çalışan alt ajanlara verebilir. Kalıcı profiller (ad, talimat, araçlar, model, klasörler) **Alt ajanlar** sayfasından tanımlanır. Sohbet başlığındaki **İzleme** düğmesi her model ve araç çağrısını zaman çizelgesiyle gösterir.

![Üç alt ajan paralel çalıştı; her biri yan panelde ayrı sekme](images/subagents-chat.png)
*Üç alt ajan paralel çalıştı; her biri yan panelde ayrı sekme*

![İzleme paneli: özet, zaman çizelgesi, kayıt listesi](images/monitoring.png)
*İzleme paneli: özet, zaman çizelgesi, kayıt listesi*

![Alt ajanlar sayfası: tanımlı profiller](images/page-subagents.png)
*Alt ajanlar sayfası: tanımlı profiller*

## Yan panel ve İzleme paneli


Ajan bir alt ajan başlattığında sohbetin sağındaki panelde o alt ajanın sekmesi açılır; alt ajanın
bağlamını ve çıktısını canlı izlersiniz. Sekmedeki **Profil olarak kaydet** ile bunu tanımlı bir
alt ajana çevirebilirsiniz. Tanımlı alt ajanlar **Alt ajanlar** sayfasından da eklenir; ana ajan
bunları sistem talimatında görür ve adıyla çağırır. Ajan da `save_subagent` aracıyla (onayınızla)
profil kaydedebilir.

Sohbet başlığındaki **İzleme** düğmesi, oturumdaki bütün çağrıları turlara göre listeler:

- Üstte özet: model/araç çağrısı sayısı, girdi/çıktı token, toplam model ve araç süresi.
- Zaman çizelgesi: model çağrıları (açık renkli kısım ilk token'a kadar geçen süre) ve araç çağrıları.
- Kayıt listesi: her satırda başlangıç zamanı, tür, özet ve süre; tur ve türe göre süzme, arama.
- Bir kayda tıklayınca: **Girdi** (o çağrıda modele giden mesajların tamamı ve araç listesi),
  **Çıktı**, **Zamanlama** (TTFT, üretim hızı, onay bekleme süresi, onay kararı) ve **Ham** olay.

## Alt ajana devam


`spawn_agents` görevinde `session` alanına, önceki sonuçta `(oturum <id>)` olarak yazan alt ajan oturum id'si verilirse yeni
alt ajan açılmaz: görev o alt ajana yeni mesaj olarak gider ve önceki bağlamı korunur (sunucu yeniden başlasa bile günlükten
geri kurulur). Yalnızca çağıran ajanın **kendi başlattığı** alt ajanlar devam ettirilebilir (başka ebeveynin ya da başka
kullanıcının oturumu reddedilir); çalışmakta olan alt ajana ikinci görev verilemez; profil (araç/MCP/skill sınırları)
ilk başlatmadaki gibi kalır, bu yüzden `session` ile `agent` birlikte verilemez. Uzun yaşayan alt ajanın bağlamı büyür;
iş bittiyse yeni alt ajan açmak daha ucuzdur.

## Ayrıca bakın

- [Projeler](projects.md) — orkestratörlü paralel çalışma
- [İzinler](permissions.md) — profil klasörleri ve araç kısıtları
