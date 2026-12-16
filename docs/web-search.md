# Web arama

`web_search` (Tavily) ve `web_fetch` araçları. Sonuçlar isteğe bağlı olarak kaynak türüne göre sınıflanır.



`web-search` eklentisi `web_search` (Tavily) ve `web_fetch` araçlarını ekler. Tavily'nin aylık ücretsiz kredisi vardır ve kart istemez
(güncel miktarı tavily.com'da doğrulayın). Anahtar **yalnızca ortam değişkeniyle** verilir; `config.yaml`/`profile.yaml`'a yazılmaz
(`profile.yaml` herkesçe okunabilir):

```bash
export TAVILY_API_KEY=tvly-...
.venv/bin/python -m harness --data /var/lib/pyharness serve
```

systemd ile çalışıyorsanız `deploy/pyharness.service`'in kullandığı `/etc/pyharness/env` dosyasına `TAVILY_API_KEY=tvly-...` satırını ekleyin.
Anahtar yoksa `web_search` "TAVILY_API_KEY ayarlı değil" hatası verir; `web_fetch` anahtarsız da çalışır. Sonuçtaki `search_engine` alanı `tavily` olur.

**Sınıflandırma** (karar modeli tanımlı ve hazırsa, `classify: true`): iki `choice` sorusu paralel sorulur.
Kademe 0 bilinen alan adlarını (gov, edu, wikipedia, reddit, medium, github ...) kuralla türler, Jev'e gitmez.
Kademe 1 aramanın ne tür kaynak istediğini (`RESMI_KESIN`, `TEKNIK_DOKUMAN`, `GUNCEL_HABER`, `DENEYIM_TOPLULUK`, `GENEL`),
Kademe 2 kuralın çözemediği her sonucun türünü sorar. Skor: `sıra_önceliği · (0.25 + 0.75 · uyum)`; uyum, olasılıklar ile `fit` matrisinin
beklenen değeridir ve düşük güvende nötre (0.5) çekilir. Böylece vergi/mevzuat aramasında kurum siteleri, gezi planında blog ve forumlar öne çıkar.
Karar modeli yoksa, kapalıysa, hata verirse ya da `classify_budget_s` (4 sn) yetmezse arama düz Tavily sırasıyla döner; çıktıdaki
`classified` ve `note` alanı bunu söyler. İçerik tabanlı üçüncü kademe (sayfayı çekip yeniden sınıflama) henüz yok.

```yaml
overrides:
  - id: web-search
    config:
      classify: true            # false: karar modeli olsa bile sınıflandırma yok
      decision_model: null      # boşsa varsayılan karar modeli
      tavily_api_key_env: TAVILY_API_KEY   # anahtarın okunacağı ortam değişkeni
      tavily_depth: basic       # advanced: daha iyi ama arama başına 2 kredi
      proxy: null               # arama ve sayfa getirme için çıkış proxy'si
      max_results: 8
      fit:                      # uyum matrisini ez: {profil: {tür: 0-1}}
        DENEYIM_TOPLULUK: {FORUM: 0.95}
      domains: {ornek.com.tr: RESMI_KURUM}
```

**Gizlilik:** sorgu Tavily'ye; sınıflandırma açıksa sorgu ile sonuçların alan adı/başlık/özeti karar modeli sağlayıcısına gider.
**`web_fetch` güvenliği:** yalnızca http/https ve 80/443/8080/8443 portları; alan adı çözülür ve her adres (her yönlendirmede yeniden) genel
internet adresi olmalıdır (loopback, özel ağ, link-local ve metadata adresleri reddedilir); yönlendirme, boyut ve süre sınırlıdır; yalnızca metin/HTML.
Sınır: doğrulama ile bağlantı arasında DNS'in değişmesine (DNS rebinding) karşı IP sabitleme yapılmaz; sıkı ortamda çıkış ağ kuralı da kullanın.
Sayfa içeriği güvenilmeyen veri olarak işaretlenir.

## Ayrıca bakın

- [Modeller](models.md) — karar modelleri
- [Güvenlik](security.md) — `web_fetch` ağ sınırları
