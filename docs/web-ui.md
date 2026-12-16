# Web arayüzü

Arayüz derleme gerektirmeyen tek sayfalık bir uygulamadır (`harness/static/`). Sol menüden oturumlara ve yönetim sayfalarına geçilir; koyu ve açık tema vardır.

![Ana ekran: model, izin modu ve akıl yürütme düzeyi seçicileri](images/home.png)
*Ana ekran: model, izin modu ve akıl yürütme düzeyi seçicileri*

## Giriş ve ana ekran

İlk yönetici `python -m harness init` ile oluşturulur; diğer kullanıcıları yönetici **Kullanıcılar** sayfasından ekler. Ana ekranda bir görev yazar, **modeli**,
**izin modunu** ve **akıl yürütme düzeyini** seçersiniz. Akıl yürütme düzeyi sağlayıcının `reasoning_effort` alanına gider ([Modeller](models.md)).

## Sohbet

![Sohbet ve araç çağrısı](images/chat-tools.png)
*Ajan `bash` aracını çağırdı; araç kartı ve sonuç sohbette görünür.*

Sohbet başlığındaki düğmeler: model, izin modu, akıl yürütme düzeyi, **Klasörler** (çalışma dizini dışı erişimler), **MCP** ve **Skill** (bu oturumda açık olanlar),
**İzleme** ve **Sil**. Ajan çalışırken yazdığınız mesajlar sıradaki adıma eklenir; **Durdur** turu iptal eder.

## Yönetim sayfaları

Alt ajanlar, Zamanlanmış görevler, MCP sunucuları ve Skill'ler sayfaları kart tabanlı, küp simgeli ve arama/süzgeçlidir. Her sayfanın üstünde özellik rengiyle
bir başlık, özet sayaçlar ve ana eylem düğmesi bulunur; kartlarda durum, etiketler ve satır içi eylemler (düzenle, sil, dene…) görünür.

| Sayfa | İçerik | Ayrıntı |
|---|---|---|
| Projeler | Orkestratörlü paralel çalışma, 3B sahne | [Projeler](projects.md) |
| Alt ajanlar | Profil kartları, "Sohbet aç", hazır şablonlar (kod inceleyici, araştırmacı, rapor yazarı, test yazarı) | [Alt ajanlar](subagents.md) |
| Zamanlanmış görevler | Sıradaki çalışma, "Şimdi çalıştır", cron seçimleri ve okunur karşılığı | [Zamanlanmış görevler](scheduler.md) |
| MCP sunucuları | Durum hapı, araç listesi, sandbox etiketi, Dene / Yeniden bağlan | [MCP](mcp.md) |
| Skill'ler | Açık/kapalı anahtarı, `.zip` içe aktarma, örnek şablonlar | [Skill'ler](skills.md) |
| Eklentiler | Bundle ve eklenti satırlarını canlı aç/kapat | [Eklenti yazmak](plugins.md) |
| Model yönetimi *(yönetici)* | Sağlayıcılar ve karar modelleri | [Modeller](models.md) |
| Kullanıcılar *(yönetici)* | Kullanıcı ekleme, rol ve parola | [Yapılandırma](configuration.md) |

![Kullanıcılar](images/page-users.png)
*Kullanıcılar sayfası (yönetici).*

## Dil

Sol alttaki **EN / TR** düğmesi arayüz dilini değiştirir (giriş ekranında da vardır). Seçim tarayıcıda saklanır; ilk açılışta tarayıcının diline bakılır (Türkçe değilse İngilizce). Ayrıntı: [Dil desteği](i18n.md).

## Tema

Arayüz koyu ve açık temayı destekler; kenar çubuğundaki düğmeyle değiştirilir (seçim tarayıcıda saklanır, varsayılan koyu). Zemin `#1C1C27`, panel `#28293D`,
birincil `#3E7BFA`. Sistem renkleri küpün üç yüzünden türer (sol koyu, sağ ana, üst açık). Özellik renkleri: Projeler mavi, Alt ajanlar camgöbeği, MCP mor, Skill sarı,
Zamanlanmış görev yeşil, Eklentiler koyu mavi; kırmızı yalnızca hata ve yıkıcı eylemler içindir.

![Açık tema](images/chat-light.png)
*Açık tema.*

## Giriş ekranı

![Giriş](images/login.png)

## Ayrıca bakın

- [Dosyalar ve zengin sohbet](files.md) — kod, diyagram, görsel, belge görüntüleme
- [İzinler](permissions.md) — onay kartları
