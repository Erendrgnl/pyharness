"""Komut satırı ve sunucu günlüğü için dil desteği (Türkçe / İngilizce).

Dil: ``HARNESS_LANG`` (``tr`` | ``en``), yoksa ``LC_ALL`` / ``LC_MESSAGES`` / ``LANG``; ikisi de yoksa İngilizce.
Kaynak dil Türkçedir: ``_("metin")`` İngilizce modda çeviri tablosuna bakar, bulamazsa metni olduğu gibi döndürür.
Web arayüzünün çevirisi ayrıdır (``static/i18n.js``); bkz. docs/i18n.md.
"""
from __future__ import annotations

import os


def detect() -> str:
    for var in ("HARNESS_LANG", "LC_ALL", "LC_MESSAGES", "LANG"):
        v = (os.environ.get(var) or "").lower()
        if v:
            return "tr" if v.startswith("tr") else "en"
    return "en"


LANG = detect()

EN: dict[str, str] = {
    "Parola: ": "Password: ",
    "Parola (tekrar): ": "Password (repeat): ",
    "parolalar eşleşmiyor": "passwords do not match",
    "Yeni parola: ": "New password: ",
    "veri dizini (varsayılan ./data ya da $HARNESS_DATA)": "data directory (default ./data or $HARNESS_DATA)",
    "PyHarness - eklenti tabanlı ajan sunucusu": "PyHarness - a plugin-based agent server",
    "Örnek: python -m harness --data ~/.pyharness init  |  python -m harness --data ~/.pyharness serve":
        "Example: python -m harness --data ~/.pyharness init  |  python -m harness --data ~/.pyharness serve",
    "veri dizinini ve ilk yöneticiyi oluştur": "create the data directory and the first administrator",
    "sunucuyu başlat": "start the server",
    "ek patch YAML dosyası": "extra patch YAML file",
    "kullanıcı işlemleri (add, passwd)": "user operations (add, passwd)",
    "İŞLEM": "ACTION",
    "kullanıcı ekle": "add a user",
    "yönetici rolüyle": "with the admin role",
    "parola değiştir": "change a password",
    "eklenti ağacını göster": "show the plugin tree",
    "dış API anahtarı üret (config.yaml için)": "generate an external API key (for config.yaml)",
    "yeni anahtar üret": "generate a new key",
    "anahtarın adı, örn. ci-pipeline": "key name, e.g. ci-pipeline",
    "anahtarın adına çalışacağı harness kullanıcı adı": "the harness username the key acts as",
    "en geniş izin modu": "widest permission mode",
    "çalışan harness sunucusu üzerinden Claude Code'a istek at (/v1/runs)": "send a request to Claude Code through a running harness server (/v1/runs)",
    "Prompt argümanlardan ya da stdin'den okunur. Sunucu adresi $HARNESS_URL, anahtar $HARNESS_API_KEY.":
        "The prompt is read from the arguments or from stdin. Server address: $HARNESS_URL, key: $HARNESS_API_KEY.",
    "istek metni; boşsa (ya da '-') stdin okunur": "request text; if empty (or '-') stdin is read",
    "API anahtarı (varsayılan $HARNESS_API_KEY; komut satırında görünmesin diye ortam değişkeni önerilir)":
        "API key (default $HARNESS_API_KEY; an environment variable is recommended so it does not show in the command line)",
    "izin modu (anahtarın modunu aşamaz)": "permission mode (cannot exceed the key's mode)",
    "akıl yürütme düzeyi": "reasoning level",
    "mevcut harness oturum kimliği; konuşmaya devam eder": "existing harness session id; continues the conversation",
    "saniye (varsayılan 900)": "seconds (default 900)",
    "prompt argümanı verilmişse stdin içeriğini de sonuna ekle": "if a prompt argument is given, also append the stdin content",
    "araç/düşünce satırlarını stderr'e yazma": "do not write tool/thinking lines to stderr",
    "akış yerine tek JSON sonuç yaz": "write a single JSON result instead of streaming",
    "Veri dizini: {0}": "Data directory: {0}",
    "Ayarlar: {0} (model servisi adresini ve API anahtarını buraya yazın)": "Settings: {0} (put the model service address and API key here)",
    "Kullanıcılar zaten var; yönetici oluşturulmadı.": "Users already exist; no administrator was created.",
    "Yönetici kullanıcı adı [admin]: ": "Administrator username [admin]: ",
    "Yönetici oluşturuldu: {0}": "Administrator created: {0}",
    "Oluşturuldu: {0} ({1})": "Created: {0} ({1})",
    "kullanıcı yok": "no such user",
    "Parola güncellendi": "Password updated",
    "Anahtar (sadece şimdi gösteriliyor; dış sisteme bunu verin):\n": "Key (shown only now; give this to the external system):\n",
    "{0} içindeki api_keys listesine ekleyin:\n": "Add to the api_keys list in {0}:\n",
    "Değişiklik yeniden başlatmadan geçerli olur. Kullanım: Authorization: Bearer <anahtar>":
        "The change takes effect without a restart. Usage: Authorization: Bearer <key>",
    "istek metni verilmedi (argüman ya da stdin)": "no request text given (argument or stdin)",
    "istek metni boş": "request text is empty",
    "API anahtarı yok: --key ya da $HARNESS_API_KEY (üretmek için: python -m harness apikey new NAME --user KULLANICI)":
        "No API key: --key or $HARNESS_API_KEY (to create one: python -m harness apikey new NAME --user USER)",
    "harness sunucusuna bağlanılamadı: {0}": "could not connect to the harness server: {0}",
    "\nbölündü (sunucudaki tur sürebilir; durdurmak için POST /v1/sessions/<id>/cancel)":
        "\ninterrupted (the turn on the server may continue; to stop it: POST /v1/sessions/<id>/cancel)",
    "yeniden başlatılıyor": "restarting",
    "zorunlu eklentiler başlatılamadı: {0}": "required plugins failed to start: {0}",
    "bundle atlandı: %s (%s)": "bundle skipped: %s (%s)",
}


def _(text: str, *args: object) -> str:
    """Metni geçerli dile çevirir; ``{0}``, ``{1}`` yer tutucuları ``args`` ile doldurulur."""
    out = EN.get(text, text) if LANG == "en" else text
    return out.format(*args) if args else out
