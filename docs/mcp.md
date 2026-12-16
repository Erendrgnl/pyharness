# MCP sunucuları

Model Context Protocol sunucuları ajana ek araçlar verir (dosya sistemi, GitHub, veritabanı…). Her kullanıcı kendi sunucularını kendi token'larıyla yönetir; ortak sunucu yoktur.

![MCP sunucuları sayfası: bir stdio ve bir uzak HTTP sunucu, alt ajan erişim matrisi](images/page-mcp.png)
*MCP sunucuları sayfası: bir stdio ve bir uzak HTTP sunucu, alt ajan erişim matrisi*



`mcp` eklentisi her kullanıcının **kendi** MCP sunucularını, kendi token'larıyla yönetmesini sağlar.
Ortak (yönetici) sunucu yoktur. Sol menüdeki **MCP sunucuları** sayfasından sunucu eklenir (stdio:
`npx ...` gibi yerel komut, ya da HTTP: uzak adres), denenir, açılıp kapatılır, yeniden bağlanılır.
Harici bir MCP paketi gerekmez (stdio ve streamable HTTP dahili).

- **Saklama:** `<veri dizini>/mcp_users/<kullanıcı_id>.json` (dizin 0700, dosya 0600). Çalışma
  dizinlerinin dışındadır; ajan dosya araçları buna erişemez. Token'lar dosyada düz metindir, arayüz
  geri göstermez (`••••••`).
- **Varsayılan kapalı:** bir sunucunun araçları ajana yalnızca o oturumda açtıysan görünür. Sohbet
  başlığındaki **MCP** düğmesinden aç/kapat; yeni oturumlar kapalı başlar. Ajan gerekirse
  `request_mcp` ile senden onay ister, `propose_mcp_server` ile yeni sunucu önerir (token vermez;
  onaylarsan kaydedilir, token'ı sayfadan sen girersin). İzinler oturum günlüğüne (`mcp/enable`) yazılır.
- **Bağlantı:** tembeldir; sunucu ancak bir oturumda açıldığında bağlanır, hiçbir oturumda açık değilse
  kapatılır. Koparsa 1→60 sn üstel bekleyişle yeniden bağlanır.
- **OAuth girişi (uzak HTTP sunucular):** sunucu 401 dönerse (OAuth isteyen uzak sunucular) sunucu kartında **Giriş yap** düğmesi
  çıkar. Harness yetkilendirme sunucusunu keşfeder (RFC 9728/8414), istemciyi dinamik kaydeder (RFC 7591) ve PKCE (S256)
  ile yetkilendirme kodu akışını yürütür; geri dönüş adresi `<tarayıcı adresi>/oauth/mcp/callback` olur (harness'e
  `http://localhost:8700` ile girmelisin; bazı sağlayıcılar uzak `http://` adresini kabul etmez, o zaman HTTPS arkasından aç).
  Belirteçler `mcp_users/<id>.json` içinde (0600) durur, süresi dolunca `refresh_token` ile yenilenir, arayüze ve ajana
  gönderilmez. Sunucuya kendi `Authorization` başlığını tanımlarsan OAuth devreye girmez. Giriş gerekiyorsa durum
  **giriş gerekli** görünür ve yeniden deneme yapılmaz; girişten sonra bağlantı kendiliğinden kurulur. **Çıkış yap**
  belirteçleri siler; sunucu adresi değişirse de silinir.
- **Alt ajanlar:** profilsiz alt ajan hiçbir MCP sunucusunu görmez. Sayfadaki "Alt ajanlara MCP erişimi" bölümünde
  bir sunucuyu profile işaretlemek **kalıcı bir izindir**: o profille çalışan ajan (alt ajan ya da o profille açılmış
  oturum) için ana oturumda açık olması ya da onay gerekmez, yani zamanlanmış görevlerde de çalışır. Sunucu, ajanın
  ilk model çağrısından önce bağlanır, tur bitince `subagent_idle_s` (30 sn) sonra bırakılır (art arda gelen alt
  ajanlar aynı bağlantıyı kullanır). Profilde araç listesi (`tools`) tanımlı olsa bile profilin MCP araçları görünür;
  yalnızca yerleşik araçlar listeyle sınırlanır. Sunucu tanımda kapalıysa (`enabled: false`) izin işlemez.
- **Onay:** `readOnlyHint` bildiren (ya da `read_only_tools` kalıbına uyan) araçlar salt okunur sayılır;
  diğerleri "Sor" modunda onay ister, "Salt okunur" modda reddedilir.
- **Çoklu kullanıcı:** araçlar `mcp<kullanıcı>__<sunucu>__<araç>` adıyla kaydedilir ve
  `ToolRegistry.add_filter` ile ajan bazında süzülür; gizlenen araç çağrılamaz. Başka kullanıcının
  sunucusu hiçbir koşulda görünmez.

Yönetici yalnızca politikayı ayarlar (`profile.yaml` → overrides):

```yaml
overrides:
  - id: mcp
    config:
      allow_stdio: true            # false: kullanıcılar yalnızca HTTP sunucu ekleyebilir
      allowed_hosts: ["*.example.internal"]   # HTTP sunucular için izinli adres kalıpları; boşsa hepsi
      max_servers_per_user: 10
```

**Güvenlik (stdio):** Sandbox açıkken (`sandbox.mode: auto/bwrap/seatbelt`) her stdio sunucusu **ajanlarla aynı yol sınırı** içinde
çalışır: yalnızca kullanıcının çalışma dizinini (`cwd`, `HOME` ve `TMPDIR` oraya alınır) ve sunucu tanımındaki klasörleri
görür (MCP sayfasında "stdio: okuyabileceği/yazabileceği klasörler"; altları dahil). Harness veri dizini (config, token'lar,
diğer kullanıcıların dosyaları) ve başka her yol işletim sistemi düzeyinde reddedilir; bağlantı denemesi ("Dene") de aynı sınırla
yapılır. Sunucu kendi programını başlatabilmek için okuma izni ister: örn. python tabanlı bir sunucu için kurulduğu klasör,
`npx` için `sandbox.extra_read_paths` (sistem geneli) ya da sunucuya klasör olarak eklenir; paket önbelleği `HOME` altındadır
(çalışma dizini). **Ağ** sunucu başına `allow_network` (varsayılan açık: çoğu MCP sunucusu uzak API'ye bağlanır) ile, yönetici
tarafından `mcp.stdio_allow_network: false` ile tümü için kapatılır. Sunucu listesinde **kısıtlı/kısıtsız** rozeti görünür.
Sandbox yoksa süreç kısıtsız çalışır (uyarı loglanır); `mcp.stdio_require_sandbox: true` bu durumda stdio sunucularının
başlamasını engeller, `mcp.sandbox_stdio: false` sarmalamayı bilerek kapatır. Sandbox yokken `allow_stdio: true` kullanıcıya
harness kullanıcısının tüm yetkisiyle komut çalıştırma imkânı verir ve veri dizinini de okuyabilir; güvenilmeyen kullanıcılar için
`allow_stdio: false` yapın ve `allowed_hosts` tanımlayın.

## Ayrıca bakın

- [İzinler](permissions.md) — araç onayı ve kayıt düzenleme
- [Güvenlik](security.md) — stdio sunucuları ve sandbox
