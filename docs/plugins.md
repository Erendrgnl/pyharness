# Eklenti yazmak

Eklentiler ayrı pip paketleri olarak sunucuya kurulur ve **Eklentiler** sayfasından canlı açılıp kapatılır.

![Eklentiler sayfası: bundle'lar ve eklenti satırları](images/page-plugins.png)
*Eklentiler sayfası: bundle'lar ve eklenti satırları*



`examples/harness-hello` eksiksiz bir örnektir:

```python
from harness.plugins.tools import add_tool, tool
name = "hello"
inject = ("tools", "system_prompt")

class Config(BaseModel):
    greeting: str = "Merhaba"

async def apply(ctx, config: Config):
    @tool(description="Birini selamlar.", read_only=True)
    async def hello_world(ex, args: HelloArgs) -> str:
        return f"{config.greeting}, {args.name}!"
    add_tool(ctx, hello_world)
```

Paket `pyproject.toml` içinde `harness.bundles` entry point'iyle bir `bundle.yaml` bildirir.
Kurulum sunucuda yapılır (arayüzden paket kurulmaz): harness'ın sanal ortamında
`pip install harness-hello` (ya da `.whl` dosyası), ardından arayüzde **Eklentiler** sayfasında
bundle'ı açın. Yeni paketler yeniden başlatmadan etkinleşir; var olan bir paketin güncellenmesi
yeniden başlatma ister.

Ajan, `harness_inspect` aracıyla çalışan sistemin servislerini, araçlarını ve eklentilerini salt
okunur olarak görebilir; eklenti yazdırırken gerçek API'leri buradan öğrenir.

## Ayrıca bakın

- [Mimari](architecture.md) — eklenti kuralları ve kancalar
