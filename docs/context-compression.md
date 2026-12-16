# Bağlam sıkıştırma

Sohbet geçmişi modelin bağlam penceresine yaklaşınca eski kısım LLM'e özetletilir; günlük değişmez, yalnızca modele giden görünüm kısalır.



Sohbet geçmişi modelin bağlam penceresine yaklaşınca `compress` eklentisi eski kısmı **LLM'e özetletir**; neyin önemli
olduğuna model karar verir (kullanıcı talimatları, kararlar, dosya yolları, durum, hatalar, bekleyen işler). Son 3 tur
aynen kalır. Ayarlar `config.yaml` içinde:

```yaml
llm:
  providers:
    - id: openai
      models: [gpt-6-luna]
      context_windows: {gpt-6-luna: 128000}   # modelin bağlam penceresi (token); tanımsızsa eşik denetimi yapılmaz
agent:
  auto_compress: true      # false = kapalı
  compress_at: 0.9         # pencerenin %90'ı dolunca (0.1-1.0)
  keep_recent_turns: 3     # son N tur sıkıştırılmaz
  compress_model: null     # özeti yazan model ("openai/gpt-6-luna" gibi); boşsa ajanın kendi modeli
```

- **Ölçü:** son model yanıtının `usage.prompt_tokens` değeri + sonradan eklenen metin (karakter/3). `usage` bir istek
  gecikmeli geldiğinden sıkıştırma, eşiği aşan yanıttan *sonraki* istekten önce çalışır; sıkıştırmadan hemen sonra
  değerler tahminle (biraz yüksek) hesaplanır. Pencereyi biraz küçük yazmak güvenli taraftır.
- **Yedek yol:** model "bağlam çok uzun" hatası verirse (`context_length`, `maximum context` vb.) pencere tanımlı
  olmasa da bir kez sıkıştırıp aynı adımı yeniden dener.
- **Günlük değişmez:** `context/compress` olayı özeti ve `upto` (ilk aynen kalan olay) taşır; yalnızca modele giden görünüm
  değişir. Sohbet ekranı geçmişi aynen gösterir, yalnızca "Bağlam sıkıştırıldı: ~X → ~Y token" satırı eklenir (özet metni
  arayüze gitmez; İzleme sekmesinde ham olayda görünür).
- **Kesim güvenli:** araç çağrısı ile sonucu hiç ayrılmaz. Önceki özet varsa yeni parçayla birleştirilir (özet büyümez).
  Tek turda şişen uzun araç döngüsünde (özetlenecek eski tur yoksa) acil durumda o turun eski adımlarının yarısı özetlenir;
  yani "son 3 tur aynen" kuralı yalnızca bu uç durumda esner.
- **Özet başarısız olursa** tur bloklanmaz; hata loglanır ve sıkıştırma bir süre yeniden denenmez (o ana kadar bağlam
  dolarsa model hatası yedek yolu tetikler).
- **Maliyet ve kayıp:** her sıkıştırma ek bir model çağrısıdır ve özet kayıplıdır (tam çıktılar/dosya içerikleri
  özetlenir, yalnızca yerleri yazılır); ajan gerekirse aracı yeniden çağırır. Önbellekli (prompt cache) modellerde
  sıkıştırma önbelleği bir kez sıfırlar.

## Ayrıca bakın

- [Claude Code sağlayıcısı](claude-code.md) — Claude Code kendi bağlamını yönetir; bu sıkıştırma uygulanmaz
- [Modeller](models.md) — `context_windows`
