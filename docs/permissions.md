# İzinler ve erişim

Üç izin modu, onay kartları, çalışma dizini dışına erişim ve ajanın kayıtları düzenlemesi. İzin modu oturum bazında seçilir.

![Ask modunda `write_file` onay kartı: İzin ver · Bu oturumda hep · Reddet](images/approval.png)
*Ask modunda `write_file` onay kartı: İzin ver · Bu oturumda hep · Reddet*

## İzin modu ve araç görünürlüğü


Ajana mod sistem promptunda söylenir ve `read-only` modda dosya yazan, komut çalıştıran, kayıt değiştiren araçlar
(`bash`, `write_file`, `edit_file`, `save_subagent`, `propose_*`, `update_*`, yazma yapan MCP araçları) ajana **hiç
gösterilmez** (çağrılamaz da); okuma araçları açık kalır. `ask` modda araçlar görünür ve onay ister (reddedileni aynen
tekrar denememesi söylenir); `auto` modda onaysız çalışır. Onayı kendi içinde alıp kayıt değiştiren araçlar
`@tool(..., read_only=True, mutates=True)` ile işaretlenir: `read_only` onay istemini, `mutates` salt okunur moddaki
görünürlüğü belirler.

## Klasör erişimi


Ajan varsayılan olarak sadece kullanıcının çalışma dizinine erişir. Başka bir yerdeki kodunuz
üzerinde çalışmasını istediğinizde:

- Ajan dışarıdaki bir yola dokunmak istediğinde arayüzde onay kartı çıkar: **Sadece bu işlem**,
  **Oturum boyunca bu yol** ya da (dosyaysa) **Oturum boyunca klasör**. Okuma ve yazma ayrı izinlerdir.
- Ajan, işe başlamadan `request_access` aracıyla bir klasör için izin de isteyebilir.
- Sohbet başlığındaki **Klasörler** düğmesinden izinleri görebilir, önceden verebilir ya da geri alabilirsiniz.
- İzinler sadece o oturum (ve alt ajanları) için geçerlidir, oturum günlüğüne yazılır ve modele bildirilir.
- Yollar sembolik bağlantılar çözüldükten sonra kontrol edilir; izin verilen kökün dışına çıkılamaz.
- Harness veri dizini (config, veritabanı, diğer kullanıcıların dizinleri), `/proc`, `/sys`, `/dev`
  ve `/` hiçbir koşulda açılamaz. `workspace.grantable_roots` ile izin verilebilecek kökleri
  sınırlayabilirsiniz (örn. `[/home, /srv/kod]`).
- `bash` aracı `cwd` ile izinli bir klasörde çalıştırılabilir (yazma izni gerekir).

### Yol sınırı: bir ajan yalnızca kendisine tanımlı köklere erişir

Bir ajanın izinli kökleri şunlardır; **bunların altındaki her alt klasör serbesttir, dışındaki hiçbir yol açılamaz**:

1. kullanıcının çalışma dizini,
2. oturuma verilen klasörler (yukarıdaki onay/`request_access`/Klasörler düğmesi; alt ajanlar bunları paylaşır),
3. **zamanlanmış görevde tanımlı klasörler** (Zamanlanmış görevler sayfası, "Okuyabileceği/Yazabileceği klasörler"). Görev ve
   başlattığı alt ajanlar yalnızca bunlara erişir; hiç tanımlanmamışsa yalnızca çalışma dizini. Etkileşimsiz oturum
   onay isteyemez, kendine izin de veremez (`request_access` reddedilir),
4. **alt ajan profilinde tanımlı klasörler** (Alt ajanlar sayfası). Profil izni kalıcıdır: ana oturumda tanımlı olmasa da,
   zamanlanmış görevlerde de geçerlidir. Profil yolları yalnızca arayüzden/RPC ile tanımlanır; ajan `save_subagent`
   ile yol ekleyemez.

Tanımlar kaydedilirken doğrulanır: yol var olmalı; `/`, harness veri dizini ve `workspace.grantable_roots` dışı yollar reddedilir.

Uygulama iki katmandadır:

- **Dosya araçları** (`read_file`, `write_file`, `edit_file`, `list_dir`, `find_files`, `grep`, `send_file`): her yol
  sembolik bağlantılar çözüldükten sonra köklere göre denetlenir. Çalışma dizininde duran ama dışarıyı gösteren bağlantılar
  listelenmez, aranmaz ve içeriği okunmaz.
- **`bash`**: `sandbox.mode: auto/bwrap/seatbelt` ile işletim sistemi düzeyinde sınırlanır (varsayılan `none`: yalnızca aşağıdaki yedek yol koruması): Linux'ta `bwrap`, macOS'ta `sandbox-exec` (Seatbelt). Windows'ta OS sandbox yoktur; `bash` (Git Bash) yalnızca yol korumasıyla denetlenir. Bu koruma `C:\…`, `/c/…` ve UNC yollarını da tanır.
  Komut yalnızca izinli kökleri ve sistem programlarını/kütüphanelerini görür; harness veri dizini, ev dizini, başka kullanıcıların
  dizinleri ve tanımsız her yol reddedilir. Okuma yalnızca izinli köklerde, yazma yalnızca yazma izni olan köklerde mümkündür.
  `HOME` ve `TMPDIR` çalışma dizinine alınır; ağ `sandbox.allow_network` ile açılır (varsayılan kapalı).
  Komutların sistem dışı programlara (örn. `/opt/anaconda3` altındaki python) erişmesi gerekiyorsa
  `sandbox.extra_read_paths: [/opt/anaconda3]` ile salt okunur olarak eklenir.
- **Sık görülen reddetmeler:** (1) `bash` aracına `cwd` verilen klasör ajanın izinli köklerinde değilse araç komutu hiç
  başlatmaz ve hangi listeye (görevin/profilin "Okuyabileceği/Yazabileceği klasörler"i) eklenmesi gerektiğini söyler.
  Sandbox açıkken `cwd` için okuma izni yeter; yazma izni yoksa komut çalışır ama yazma `Operation not permitted` ile
  reddedilir ve çıktıya `[sandbox]` notu eklenir. Bir `python -m venv`, `pip install`, `npm install` gibi komut klasöre
  yazar, bu yüzden klasör **yazma** listesinde olmalıdır. (2) `pip`/`curl`/`git clone` gibi ağ gerektiren komutlar
  `sandbox.allow_network: false` iken "name resolution" hatasıyla düşer (not da bunu belirtir). (3) Başlatılan program
  (örn. pyenv/conda python'u) sistem yollarının dışındaysa kurulu olduğu klasör `sandbox.extra_read_paths`'e eklenir.
- **Sandbox yoksa** (`mode: none` ya da `auto` ama `bwrap`/`sandbox-exec` bulunamadı) **yedek yol koruması** devreye girer
  (`sandbox.path_guard: true`, varsayılan; kod: `harness/pathguard.py`). `bash` komutu çalışmadan önce metni incelenir; komutun
  dokunduğu her yol ajanın izinli köklerinden (çalışma dizini, oturum/görev/profil klasörleri, altları dahil) birinde değilse
  komut **hiç başlatılmaz** ve hata hangi yolun engellendiğini ve ajanın nerelere erişebildiğini söyler. Sistem programları ve
  kütüphaneleri (`/usr`, `/bin`, `/opt/homebrew`...) ile `extra_read_paths` yalnızca okunabilir; yazma yalnızca yazma kökünde.
  Denetim: komut metnindeki tüm yol benzeri parçalar (tırnak, `$(...)`, here-doc içi dahil), `cd` zinciri izlenerek göreli yollar,
  `..`, var olan sembolik bağlantılar, yönlendirme ve yazan komutların (rm, mv, cp, touch, mkdir, tee, ln, `sed -i`...) hedefleri,
  glob'lar (`/e*/passwd`). Güvenle incelenemeyen yapılar reddedilir: `eval`, `source`, `sh -c`, kabuğa boru, `sudo`, `$HOME`/`$PWD`
  gibi yol içeren ortam değişkenleri, önek taşıyan `$DEĞİŞKEN`/`{a,b}` ile kurulan yollar. Bu koruma açıkken **gözetimsiz oturumlar
  (zamanlanmış görev, API, alt ajanlar) da `bash` kullanabilir**, ama yalnızca izinli köklerde. `path_guard: false` yapılırsa
  sandbox yokken gözetimsiz oturumlar `bash` kullanamaz (`allow_unconfined_unattended: true` ile bilerek açılabilir, önerilmez).
  **Bu bir güvenlik sınırı değil, yedek korumadır:** yorumlayıcıların (python, node, perl, awk) içinde hesaplanan yollar ya da
  çalışma dizinine yazılmış bir betiğin içindekiler görülmez (`python3 -c "open(chr(47)+'etc/hosts')"` geçer); programların
  kendi eriştiği yerler (HOME altındaki önbellekler) denetlenmez. Gerçek bir sınır için sandbox gerekir; MCP stdio sunucuları da
  sandbox yoksa bu korumanın dışındadır.
- Bilinen sınırlar: MCP **stdio** sunucuları da aynı sandbox ile sarılır (bkz. MCP bölümü); sandbox yoksa kısıtsız çalışırlar. Seatbelt'te dosya/dizin **adları ve boyutları**
  (stat) yol tahmin edilirse görülebilir, **içerik ve dizin listesi** görülemez. `sandbox-exec` Apple tarafından kullanımdan
  kaldırılmış (deprecated) ama çalışan bir araçtır. `bwrap` yolu bu geliştirmede yalnızca birim testleriyle doğrulandı
  (geliştirme makinesi macOS); Linux'ta canlı doğrulama gerekir.

## Ajanın kayıt düzenlemesi (onaylı)


Ajan, kullanıcı onayıyla şunları düzenleyebilir; hepsi **her modda** (auto dahil) onay kartı açar ve kartta
eski → yeni değerler (çok satırlı metinlerde fark) gösterilir. Yalnızca kullanıcıyla etkileşimli ana oturumlar
istekte bulunabilir; alt ajanlar ve API oturumları reddedilir.

| Araç | Ne düzenler |
|---|---|
| `update_skill` | skill açıklaması, SKILL.md, bir ek dosya |
| `update_mcp_server` | açıklama, komut/argüman ya da adres, araç süzgeçleri, açık/kapalı. Token, ortam değişkeni ve başlıklar **değiştirilemez** (kullanıcı arayüzden girer), tür değişmez, politika (`allow_stdio`, `allowed_hosts`) yine uygulanır |
| `save_subagent` | alt ajan profili (açıklama, talimat, izinli araçlar); yalnızca verilen alanlar değişir. Not: bu araç eskiden onaysız çalışırdı |

## Ayrıca bakın

- [Güvenlik](security.md) — sandbox, path_guard ve dağıtım önerileri
- [Claude Code sağlayıcısı](claude-code.md) — Claude Code için izin eşlemesi
