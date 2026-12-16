# Dosyalar ve zengin sohbet

Dosya yükleme/indirme ve sohbette Markdown, kod, diyagram, görsel, video ve belge görüntüleme.

![Tablo, sözdizimi renkli kod ve diff](images/chat-rich-1.png)
*Tablo, sözdizimi renkli kod ve diff*

![mermaid diyagramı](images/chat-rich-2.png)
*mermaid diyagramı*

## Dosya yükleme


Sohbetteki **📎** düğmesi (ya da dosyayı sohbet alanına sürükle-bırak / panodan yapıştır) dosyayı kullanıcının
çalışma dizinindeki `uploads/` klasörüne yükler ve mesaja `[Yüklenen dosya: uploads/ad.ext]` satırı ekler; ajan dosyayı
normal dosya araçlarıyla okur. Çalışma dizini kullanıcı başınadır (oturum başına değil), yani yüklenen dosya o
kullanıcının bütün oturumlarında görünür. Kapatmak için `uploads` eklentisini devre dışı bırak (düğme kaybolur).

Eklenti ayarları (`profile.yaml` → `overrides: - id: uploads, config: {...}`): `max_mb` (dosya başına, 25),
`user_quota_mb` (klasör toplamı, 1024), `subdir` (`uploads`). Dosya adı temizlenir, var olanın üzerine yazılmaz
(`ad (1).ext`), `uploads` klasörü sembolik bağlantıysa yükleme reddedilir. Dosyanın türü denetlenmez ve içeriği
taranmaz; yüklenen bir dosya ajana girdi olarak gidebilir, tanımadığın kaynaktan dosya yükleme.

## Dosya indirme


Ajanın `send_file(path, note)` aracıyla sohbette sunduğu dosya, araç kartının özetinde **⬇ ad (boyut)** bağlantısı olarak
görünür (geçmiş oturumlarda da). Yalnızca `send_file` bağlantı üretir: ajanın `write_file` ile yazdığı ya da betikle
ürettiği dosyalar, ajan teslim etmeyi seçmedikçe indirme sunmaz; yalnızca dosyanın yolunu yazmak da indirilebilir yapmaz.

İndirme `GET /api/download?session=<oturum>&path=<yol>` ile olur ve **o oturumun ajanının okuyabildiği** yollarla
sınırlıdır: kullanıcı yalnızca kendi oturumundan, çalışma dizini ve o oturuma verilmiş klasör izinleri altından
indirebilir; harness veri dizini ve sistem dizinleri korunur, sembolik bağlantılar çözülüp denetlenir. Yanıt her zaman
`application/octet-stream` + `attachment` + `nosniff` olduğundan yüklenen HTML tarayıcıda çalışmaz. Tek seferlik okuma izni
indirmeye yetmez (klasör iznini oturum boyunca ver). Boyut sınırı `downloads` eklentisinin `max_mb` ayarıdır (200).

## Sohbette görsel, video, kod ve belge gösterimi


Sohbet metni Markdown olarak çizilir. Ajan şunları kullanabilir:

- **Kod bloğu:** ` ```python ` gibi dil etiketli bloklar renklendirilir; satır numarası, "Kopyala" düğmesi ve
  uzun bloklarda "Tümünü göster" bulunur. `diff` blokları eklenen/silinen satırları boyar.
  ` ```html ` bloklarında "Önizle" düğmesi çıkar (betikler çalışmaz).
- **Diyagram:** ` ```mermaid ` blokları SVG diyagrama dönüşür; "Kaynak" düğmesiyle koda geçilir.
- **Görsel ve video:** `![açıklama](klasor/resim.png)` görseli, `![](klip.mp4)` video oynatıcıyı açar
  (png, jpg, gif, webp, svg, mp4, webm, mov, mp3, wav…). Görsele tıklayınca tam ekran açılır.
  `[Rapor](rapor.docx)` gibi dosya bağlantıları görüntüleyicide açılır.
- **`present_file` aracı:** Ajan oluşturduğu dosyayı sohbette kart olarak gösterir. Görsel, video, ses, kod,
  markdown ve mermaid kartta satır içi görünür; pdf, docx, pptx, xlsx, csv ve html için **Aç** tam ekran
  görüntüleyiciyi açar. Her kartta **İndir** vardır. Önizlenemeyen dosyalar (zip, ikili veri) için mevcut `send_file` aracı kalır.

| Tür | Görüntüleyici |
|---|---|
| docx | `docx-preview` (sayfa düzeni, tablo, görsel, üst/alt bilgi) |
| pptx | `pptx-preview` (slaytlar alt alta). pptxgenjs çıktısındaki artık şablon kayıtları yüklemeden önce temizlenir |
| xlsx, csv, tsv | SheetJS: sayfa sekmeleri, ilk 2000 satır ve 60 sütun |
| pdf | tarayıcının yerleşik PDF görüntüleyicisi |
| html | `sandbox="allow-scripts"` iframe: betikler çalışır ama sayfa uygulamanın çerezine ve API'sine erişemez, ağ isteği yapamaz |
| kod, markdown, mermaid | highlight.js, marked, mermaid; markdown için "Kaynak" düğmesi |

Belgeler **yalnızca görüntülenir**; düzenlemeyi ajan araçlarla (python-docx, python-pptx, openpyxl vb.) yapar.
Docx/pptx/xlsx dosyalarını üretecek kütüphaneler sunucunun ortamında kurulu olmalıdır.

**Dosya erişimi** `GET /files/{oturum}?p=<yol>` ile sunulur ve ajanın dosya araçlarıyla aynı kuralları uygular:
yalnızca oturum sahibi, yalnızca çalışma dizini ve oturumda verilmiş izinler; harness veri dizini, sistem dizinleri
ve başka kullanıcıların dizinleri 404 döner. `present_file` çalışma dizini dışındaki bir dosya için "Sadece bu işlem"
onayı alırsa tarayıcının dosyayı yükleyebilmesi için yalnızca o dosyaya oturum boyunca okuma izni yazılır.
HTML ve SVG dosyaları `Content-Security-Policy: sandbox` ile sunulur. HTML dosyası kendi dışındaki göreli
dosyaları (css, js, görsel) yükleyemez; tek dosyada, gömülü (inline/data:) olmalıdır.

Ön yüz kütüphaneleri `harness/static/vendor/` altında hazır paketlenmiştir; çalışma zamanında Node, CDN ya da internet
gerekmez. Yeniden üretmek için (yalnızca geliştirme makinesinde): `frontend/build.sh`.

## Ayrıca bakın

- [İzinler](permissions.md) — dosya erişim kuralları
