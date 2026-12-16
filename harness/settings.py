"""Sunucu ayarları: ``data_dir/config.yaml``.

API anahtarları dosyaya düz yazılabilir ama ``api_key_env`` ile ortam
değişkeninden okunması önerilir.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field


class ServerSettings(BaseModel):
    host: str = "127.0.0.1"
    port: int = 8700
    # Tarayıcının sunucuya ulaştığı adresler (Host başlığı kontrolü). Boşsa her Host kabul edilir.
    trusted_hosts: list[str] = Field(default_factory=list)
    # HTTPS arkasında çalışıyorsanız true yapın (cookie Secure olur)
    secure_cookies: bool = False
    session_days: int = 7


class ProviderSettings(BaseModel):
    id: str
    base_url: str = ""  # örn. http://llm.example.internal:8000/v1 (api=claudecode iken gerekmez)
    api_key: str | None = None
    api_key_env: str | None = None
    models: list[str] = Field(default_factory=list)
    # Kendi sertifika otoriteniz varsa CA dosyasının yolu; false = doğrulama yok
    verify: bool | str = True
    timeout: float = 600.0
    extra_headers: dict[str, str] = Field(default_factory=dict)
    # İstek gövdesine eklenecek alanlar (örn. {"temperature": 0.2})
    extra_body: dict = Field(default_factory=dict)
    max_tokens: int | None = None
    # "chat": /chat/completions (varsayılan). "responses": OpenAI /responses; bazı modellerde araç çağrısı ile
    # reasoning_effort yalnızca bu uç noktada birlikte kullanılabilir.
    api: Literal["chat", "responses", "claudecode"] = "chat"
    # api=responses iken akıl yürütme özeti isteği ("auto" | "concise" | "detailed"); boşsa özet istenmez
    reasoning_summary: str | None = None
    # --- api=claudecode: modeli değil, yerel Claude Code CLI'ını (``claude -p``) çalıştırır ---
    cli_command: str = "claude"                                  # çalıştırılacak komut ya da tam yol
    cli_args: list[str] = Field(default_factory=list)            # her çağrıya eklenen ek bayraklar
    cli_env: dict[str, str] = Field(default_factory=dict)        # CLI sürecine eklenen ortam değişkenleri
    allow_bypass: bool = False       # true: "auto" mod = bypassPermissions (Claude Code'un tüm araçları onaysız, kısıtsız)
    restricted: bool = False         # true: claude --restricted (komut çalıştıran araçlar kapalı, dosya araçları çalışma dizinine kilitli)
    bridge_url: str | None = None    # onay köprüsü adresi (varsayılan http://127.0.0.1:<server.port>)
    # Model başına bağlam penceresi (token), örn. {"gpt-6-luna": 128000}. Otomatik sıkıştırma bunu kullanır;
    # tanımsız modelde eşik tabanlı sıkıştırma çalışmaz (yalnızca "bağlam çok uzun" hatasında devreye girer).
    context_windows: dict[str, int] = Field(default_factory=dict)

    def resolved_key(self) -> str | None:
        if self.api_key_env:
            return os.environ.get(self.api_key_env) or self.api_key
        return self.api_key


class LLMSettings(BaseModel):
    providers: list[ProviderSettings] = Field(default_factory=list)
    default: str | None = None  # "provider_id/model"


class DecisionModelSettings(BaseModel):
    """Karar modeli (sohbet modeli değil): durum + sorular girer, olasılıklı cevap çıkar."""
    id: str
    protocol: Literal["systemone", "decisions"] = "systemone"
    enabled: bool = True
    base_url: str
    path: str = ""
    model: str = ""
    api_key: str | None = None
    api_key_env: str | None = None
    timeout_s: float = Field(10.0, ge=0.5, le=120)

    def key(self) -> tuple[str | None, str | None]:
        """(anahtar, kaynak): ortam değişkeni dosyadaki anahtara üstündür."""
        if self.api_key_env and os.environ.get(self.api_key_env):
            return os.environ[self.api_key_env], "env"
        if self.api_key:
            return self.api_key, "file"
        return None, None


class AgentSettings(BaseModel):
    max_steps: int = 50
    default_mode: Literal["auto", "ask", "read-only"] = "ask"
    approval_timeout_s: int = 900
    persona: str = (
        "You are a helpful software agent. You complete tasks by using tools in the user's working "
        "directory. Answer briefly and clearly, in the language the user writes in."
    )
    max_subagent_depth: int = 2
    # Otomatik bağlam sıkıştırma: model bağlamının compress_at oranına gelince eski geçmişi LLM özetler
    auto_compress: bool = True
    compress_at: float = Field(0.9, gt=0.1, le=1.0)
    keep_recent_turns: int = Field(3, ge=1)       # son N tur sıkıştırılmadan, aynen kalır
    compress_model: str | None = None             # özeti yazan model; boşsa ajanın kendi modeli


class WorkspaceSettings(BaseModel):
    root: str | None = None  # boşsa data_dir/workspaces
    per_user: bool = True
    # Çalışma dizini dışına erişim izni sadece bu kökler altında verilebilir.
    # Boşsa her yer istenebilir (sistem dizinleri ve harness veri dizini hariç).
    grantable_roots: list[str] = Field(default_factory=list)


class SandboxSettings(BaseModel):
    # bash komutlarının dosya sistemi sınırı. Ajan yalnızca kendi izinli köklerini (çalışma dizini + verilen klasörler +
    # profil/zamanlanmış görev yolları) ve altlarını görür.
    #   none    : (varsayılan) kısıtsız çalışır; path_guard açıksa komut metni çalışmadan önce denetlenir (yedek koruma)
    #   auto    : Linux'ta bwrap, macOS'ta sandbox-exec (Seatbelt) varsa onu kullanır; hiçbiri yoksa none
    #   bwrap   : bubblewrap (Linux); yoksa başlangıçta hata verir
    #   seatbelt: sandbox-exec (macOS); yoksa başlangıçta hata verir
    #   none    : kısıtsız. Yol sınırı YOKTUR; gözetimsiz (zamanlanmış/API) ajanlar bu modda bash kullanamaz
    mode: Literal["auto", "none", "bwrap", "seatbelt"] = "none"
    allow_network: bool = False
    # Komutların okuyabileceği ek sistem yolları (örn. python'un kurulu olduğu /opt/anaconda3). Yazma izni vermez.
    extra_read_paths: list[str] = Field(default_factory=list)
    # OS sandbox yokken (mode none ya da auto'nun bulamaması) bash komutu çalışmadan önce metni denetlenir: izinli köklerin
    # (çalışma dizini, oturum/görev/profil klasörleri) dışına dokunan komut başlatılmaz. Yedek korumadır, güvenlik SINIRI
    # değildir (python/node gibi yorumlayıcı içindeki yollar görülmez). Açıkken gözetimsiz ajanlar da bash kullanabilir.
    path_guard: bool = True
    # path_guard kapalıyken ve sandbox yokken gözetimsiz ajanlara kısıtsız bash izni vermek (önerilmez)
    allow_unconfined_unattended: bool = False


class SchedulerSettings(BaseModel):
    # IANA saat dilimi, örn. Europe/Istanbul. Boşsa sunucunun yerel saati.
    timezone: str | None = None


class ApiKeySettings(BaseModel):
    """Dış sistemlerin /v1 API'si için anahtar. ``python -m harness apikey new`` ile üretin."""
    name: str
    user: str  # anahtarın adına çalışacağı harness kullanıcı adı
    mode: Literal["auto", "ask", "read-only"] = "read-only"
    key_sha256: str | None = None  # önerilen: anahtarın SHA-256 özeti
    key_env: str | None = None  # ya da anahtarı tutan ortam değişkeni
    key: str | None = None  # ya da düz anahtar (önerilmez)


class Settings(BaseModel):
    server: ServerSettings = Field(default_factory=ServerSettings)
    llm: LLMSettings = Field(default_factory=LLMSettings)
    decision_models: list[DecisionModelSettings] = Field(default_factory=list)
    decision_default: str | None = None
    agent: AgentSettings = Field(default_factory=AgentSettings)
    workspace: WorkspaceSettings = Field(default_factory=WorkspaceSettings)
    sandbox: SandboxSettings = Field(default_factory=SandboxSettings)
    scheduler: SchedulerSettings = Field(default_factory=SchedulerSettings)
    api_keys: list[ApiKeySettings] = Field(default_factory=list)

    @classmethod
    def load(cls, path: Path) -> "Settings":
        if not path.exists():
            return cls()
        return cls.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")) or {})


DEFAULT_CONFIG = """\
# PyHarness sunucu ayarları
server:
  host: 127.0.0.1          # ağa açmak için 0.0.0.0; o zaman HTTPS ters vekil + trusted_hosts + secure_cookies kullanın
  port: 8700
  trusted_hosts: []        # örn. ["harness.example.internal:8700"]; boşsa her Host kabul edilir
  secure_cookies: false    # HTTPS arkasındaysa true
  session_days: 7

llm:
  providers:
    - id: local
      base_url: http://127.0.0.1:8000/v1     # OpenAI uyumlu servis (vLLM, Ollama, LiteLLM, OpenAI, ...)
      api_key_env: HARNESS_LLM_API_KEY        # anahtar ortam değişkeninden
      # api_key: sk-...                       # ya da doğrudan
      models: [my-model]                      # servisin model adları
      verify: true                            # kendi CA'nız: /etc/ssl/internal-ca.pem
      timeout: 600
  default: local/my-model

agent:
  max_steps: 50
  default_mode: ask          # auto | ask | read-only
  approval_timeout_s: 900
  max_subagent_depth: 2

workspace:
  per_user: true             # her kullanıcıya ayrı çalışma dizini
  grantable_roots: []        # örn. [/home, /srv/kod]; dışarı erişim izni sadece bunların altında verilebilir

sandbox:
  mode: none                 # none | auto | bwrap (Linux) | seatbelt (macOS). none: OS sandbox yok, path_guard denetler
  allow_network: false       # bash komutlarında ağ (sandbox açıkken geçerli)
  extra_read_paths: []       # komutların okuyabileceği ek sistem yolları, örn. [/opt/anaconda3]
  path_guard: true           # sandbox yokken bash komutunun yolları çalışmadan önce denetlenir (yedek koruma)

scheduler:
  timezone: Europe/Istanbul  # zamanlanmış görevlerin saat dilimi

# Dış sistemlerin /v1 API'si için anahtarlar. Yeni anahtar üretmek için:
#   python -m harness apikey new ci-pipeline --user alice --mode read-only
# Komut anahtarı bir kez gösterir ve buraya yapıştırılacak satırları yazar.
# Bu bölümdeki değişiklikler yeniden başlatmadan geçerli olur.
api_keys: []
"""


DEFAULT_CONFIG_EN = """\
# PyHarness server settings
server:
  host: 127.0.0.1          # 0.0.0.0 to expose to the network; then use an HTTPS reverse proxy + trusted_hosts + secure_cookies
  port: 8700
  trusted_hosts: []        # e.g. ["harness.example.internal:8700"]; if empty every Host is accepted
  secure_cookies: false    # true when behind HTTPS
  session_days: 7

llm:
  providers:
    - id: local
      base_url: http://127.0.0.1:8000/v1     # OpenAI-compatible service (vLLM, Ollama, LiteLLM, OpenAI, ...)
      api_key_env: HARNESS_LLM_API_KEY        # key from an environment variable
      # api_key: sk-...                       # or directly
      models: [my-model]                      # the service's model names
      verify: true                            # your own CA: /etc/ssl/internal-ca.pem
      timeout: 600
  default: local/my-model

agent:
  max_steps: 50
  default_mode: ask          # auto | ask | read-only
  approval_timeout_s: 900
  max_subagent_depth: 2

workspace:
  per_user: true             # a separate working directory per user
  grantable_roots: []        # e.g. [/home, /srv/code]; access outside the working directory can only be granted under these

sandbox:
  mode: none                 # none | auto | bwrap (Linux) | seatbelt (macOS). none: no OS sandbox, path_guard checks commands
  allow_network: false       # network for bash commands (applies while the sandbox is on)
  extra_read_paths: []       # extra system paths commands may read, e.g. [/opt/anaconda3]
  path_guard: true           # without a sandbox, bash command paths are checked before running (fallback protection)

scheduler:
  timezone: UTC              # time zone of scheduled tasks (e.g. Europe/Istanbul)

# Keys for external systems using the /v1 API. To create a new key:
#   python -m harness apikey new ci-pipeline --user alice --mode read-only
# The command shows the key once and prints the lines to paste here.
# Changes in this section take effect without a restart.
api_keys: []
"""
