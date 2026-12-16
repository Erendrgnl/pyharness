# Modeller ve sağlayıcılar

PyHarness modeli üç farklı biçimde kullanabilir: OpenAI uyumlu `/chat/completions` servisi, OpenAI `/responses` ve yerel **Claude Code CLI**. Sağlayıcılar `config.yaml`'ın `llm.providers` listesinde tanımlanır ya da yönetici arayüzündeki **Model yönetimi** sayfasından eklenir; kayıt `config.yaml`'a yazılır ve yeniden başlatma gerekmez. Model referansı `sağlayıcı/model` biçimindedir (örn. `local/my-model`).

![Model yönetimi: iki sağlayıcı; Claude Code kartı yerel CLI olarak gösterilir](images/page-models.png)
*Model yönetimi: iki sağlayıcı; Claude Code kartı yerel CLI olarak gösterilir*

![Sağlayıcı düzenleme penceresi: API türü Sohbet, Responses ya da Claude Code olabilir](images/models-edit-claudecode.png)
*Sağlayıcı düzenleme penceresi: API türü Sohbet, Responses ya da Claude Code olabilir*

## OpenAI uyumlu servis notları

- Servis OpenAI uyumlu olmalı ve **tool calling** desteklemeli. vLLM için sunucu genellikle
  `--enable-auto-tool-choice --tool-call-parser <ayrıştırıcı>` bayraklarıyla başlatılmalı.
- Kendi sertifika otoriteniz varsa `verify: /etc/ssl/internal-ca.pem`; sistem proxy ayarları yok sayılır.
- `extra_body` ile isteğe sabit alanlar eklenebilir (`temperature` vb.), `extra_headers` ile başlıklar.
- DeepSeek'in `reasoning_content` alanı arayüzde "Düşünce" olarak gösterilir ve modele geri gönderilmez.
- Stream desteklemeyen servisler için tek JSON yanıtı da işlenir.


## Akıl yürütme düzeyi ve OpenAI `/responses`


Sohbet başlığındaki **Akıl yürütme** seçicisi oturum bazında `reasoning_effort` gönderir (varsayılan: sağlayıcının
`extra_body` değeri). Bazı OpenAI modelleri `/chat/completions` üzerinde araç çağrısı ile akıl yürütmeyi birlikte
kabul etmez (`Function tools with reasoning_effort are not supported`). Böyle sağlayıcıda `api: responses` verin:

```yaml
llm:
  providers:
    - id: openai
      base_url: https://api.openai.com/v1/
      api: responses              # varsayılan: chat (/chat/completions)
      reasoning_summary: auto     # isteğe bağlı: akıl yürütme özetini sohbette göster (hesap doğrulaması gerekebilir)
```

Responses adaptörü durumsuz çalışır (`store: false`, her turda tam geçmiş); ajanın geri kalanı değişmez.

## Karar modelleri

Sohbet modeli dışında, metin üretmeyen **karar modelleri** tanımlanabilir (`decision_models`, protokol `systemone` ya da `decisions`).
Durum ve seçenekli sorular girer, olasılıklı cevap çıkar. Ajan bunu `decide` aracıyla çağırır; web aramasındaki kaynak sınıflandırması da
bunu kullanır ([Web arama](web-search.md)). Karar modeli tanımlanınca kullanıcıya nasıl kullanılacağını anlatan `jev-decisions` skill'i otomatik eklenir.

## Ayrıca bakın

- [Claude Code sağlayıcısı](claude-code.md) — `api: claudecode` ayrıntıları
- [Yapılandırma](configuration.md) — tüm sağlayıcı alanları
- [Bağlam sıkıştırma](context-compression.md) — `context_windows` ayarı
