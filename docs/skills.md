# Skill'ler

Skill, ajana gerektiğinde okuttuğunuz talimat klasörüdür (`SKILL.md` ve yardımcı dosyalar). Claude skill biçimiyle uyumludur.

![Skill'ler sayfası: açık/kapalı anahtarı, dosya sayısı ve boyutu](images/page-skills.png)
*Skill'ler sayfası: açık/kapalı anahtarı, dosya sayısı ve boyutu*



`skills` eklentisi her kullanıcının **kendi** skill'lerini (talimat klasörleri) yönetmesini sağlar; ortak skill yoktur.
Bir skill, frontmatter'lı (`name`, `description`) bir `SKILL.md` ve isteğe bağlı yardımcı metin dosyalarıdır
(Claude skill biçimiyle uyumlu; `.zip` olarak içe aktarılabilir). Dosyalar
`<veri>/skills_users/<kullanıcı_id>/<skill>/` altında, çalışma dizinlerinin dışında tutulur (0700/0600); ajanın
dosya araçları bunlara yazamaz.

- **Kademeli açılım:** sistem promptuna yalnızca açık skill'lerin `ad: açıklama` satırı girer; ajan içeriği
  `skill_read(skill, file?)` ile gerektiğinde okur. `skill_list`, `request_skill`, `propose_skill` da vardır.
- **Aç/kapa (iki katman):** Skill'ler sayfasında genel açık/kapalı (varsayılan açık); sohbet başlığındaki **Skill**
  düğmesiyle yalnızca o oturum için ezilir (oturum günlüğüne `skills/set` yazılır). Kapalı skill hem listeden
  gizlenir hem de okunamaz. Ajan kapalı bir skill'i `request_skill` ile (onay kartı) isteyebilir.
- **Alt ajanlar:** profilsiz alt ajan hiçbir skill'i görmez. Skill'ler sayfasında bir skill'i profile işaretlemek
  **kalıcı bir izindir**: o profille çalışan ajan için ana oturumda açık olması gerekmez (zamanlanmış görevlerde de
  çalışır) ve profildeki araç listesi `skill_read`/`skill_list`'i gizlemez. Skill'in genel "Açık" anahtarı kapalıysa
  izin işlemez.
- **Dikkat (yetki):** profil izni, o profili başlatabilen her ajanın (alt ajan olarak çağıran ana ajan dahil) o
  MCP/skill'e erişmesi demektir; ana oturumda kapalı olması engel değildir. Profili yalnızca ihtiyacı olan
  sunucu/skill'lerle sınırlı tut.
- **Ajan skill önerirse:** `propose_skill` onay kartında içeriğin tamamını gösterir; onaylanan skill **kapalı** kaydedilir.
- **Ajan skill düzenlerse:** `update_skill` (açıklama, SKILL.md, ek dosya) her zaman onay ister; kartta eski→yeni/fark görünür, açık/kapalı durumu değişmez. Yalnızca sahibinin skill'i düzenlenir.
- **Sınırlar:** skill başına 1 MB, dosya başına 100 KB, en fazla 30 yardımcı dosya; plugin ayarları
  `max_skills_per_user` (100) ve `max_listed` (promptta en fazla kaç satır, 50).
- v1'de skill'ler yalnızca **okunur**, içindeki script'ler çalıştırılmaz. Zip içe aktarmada sembolik bağlantı reddedilir,
  metin olmayan/büyük dosyalar atlanır ve bildirilir. Skill içeriği ajana talimat olarak girer; tanımadığın kaynaktan skill alma.

## Ayrıca bakın

- [Claude Code sağlayıcısı](claude-code.md) — otomatik eklenen `claude-code` skill'i
- [MCP sunucuları](mcp.md) — aynı profil izin modeli
