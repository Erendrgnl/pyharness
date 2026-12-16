"""Kullanıcılar, oturum çerezleri ve API anahtarları (ctx.auth).

- Parolalar scrypt ile saklanır (ek bağımlılık yok).
- Tarayıcı oturumu: HMAC imzalı, HttpOnly, SameSite=Strict çerez. Parola
  değişince eski çerezler geçersizleşir.
- Dış API anahtarları ``config.yaml`` içindeki ``api_keys`` bölümünde tanımlanır
  (``python -m harness apikey new`` ile üretilir); dosyaya anahtarın kendisi değil
  SHA-256 özeti yazılır. Her anahtar bir kullanıcı adına ve bir izin modunda çalışır.
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import os
import secrets
import time
from collections import defaultdict, deque
from typing import Any

from harness.settings import ApiKeySettings, Settings

log = logging.getLogger("harness.auth")

name = "auth"
inject = ("db",)

COOKIE = "hx_session"

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL UNIQUE,
    pw_hash TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'user',
    disabled INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL
);
"""

USER_FIELDS = "id, username, role, disabled, created_at"


def hash_password(password: str) -> str:
    salt = os.urandom(16)
    n, r, p = 2**14, 8, 1
    digest = hashlib.scrypt(password.encode(), salt=salt, n=n, r=r, p=p, dklen=32)
    return f"scrypt${n}${r}${p}${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        _, n, r, p, salt, digest = stored.split("$")
        calc = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=int(n), r=int(r), p=int(p), dklen=32)
        return hmac.compare_digest(calc.hex(), digest)
    except (ValueError, TypeError):
        return False


def load_secret(path) -> bytes:
    if path.exists():
        return bytes.fromhex(path.read_text(encoding="utf-8").strip())
    key = secrets.token_bytes(32)
    path.write_text(key.hex(), encoding="utf-8")
    os.chmod(path, 0o600)
    return key


class Auth:
    def __init__(self, ctx, db, secret: bytes) -> None:
        self.ctx = ctx
        self.db = db
        self.secret = secret
        self._failures: dict[str, deque] = defaultdict(deque)
        self._keys: list[ApiKeySettings] = []
        self._keys_mtime: float | None = None

    # ---------------------------------------------------------------- users
    async def create_user(self, username: str, password: str, role: str = "user") -> dict[str, Any]:
        username = username.strip()
        if not username or len(password) < 8:
            raise ValueError("kullanıcı adı boş olamaz, parola en az 8 karakter olmalı")
        if role not in ("admin", "user"):
            raise ValueError("rol admin ya da user olmalı")
        uid = await self.db.execute(
            "INSERT INTO users(username, pw_hash, role, created_at) VALUES(?,?,?,?)",
            (username, hash_password(password), role, time.time()),
        )
        return await self.get_user(uid)

    async def get_user(self, uid: int) -> dict[str, Any] | None:
        return await self.db.fetchone(f"SELECT {USER_FIELDS} FROM users WHERE id=?", (uid,))

    async def list_users(self) -> list[dict[str, Any]]:
        return await self.db.fetchall(f"SELECT {USER_FIELDS} FROM users ORDER BY id")

    async def update_user(self, uid: int, *, role: str | None = None, disabled: bool | None = None,
                          password: str | None = None) -> dict[str, Any]:
        if role is not None:
            if role not in ("admin", "user"):
                raise ValueError("geçersiz rol")
            await self.db.execute("UPDATE users SET role=? WHERE id=?", (role, uid))
        if disabled is not None:
            await self.db.execute("UPDATE users SET disabled=? WHERE id=?", (int(disabled), uid))
        if password is not None:
            if len(password) < 8:
                raise ValueError("parola en az 8 karakter olmalı")
            await self.db.execute("UPDATE users SET pw_hash=? WHERE id=?", (hash_password(password), uid))
        return await self.get_user(uid)

    async def count_users(self) -> int:
        row = await self.db.fetchone("SELECT COUNT(*) AS n FROM users")
        return row["n"]

    # ---------------------------------------------------------------- login
    def _limited(self, ip: str) -> bool:
        q = self._failures[ip]
        now = time.time()
        while q and q[0] < now - 300:
            q.popleft()
        return len(q) >= 10

    async def login(self, username: str, password: str, ip: str) -> dict[str, Any] | None:
        if self._limited(ip):
            raise PermissionError("çok fazla başarısız deneme; 5 dakika sonra tekrar deneyin")
        row = await self.db.fetchone("SELECT * FROM users WHERE username=?", (username.strip(),))
        if row is None or row["disabled"] or not verify_password(password, row["pw_hash"]):
            self._failures[ip].append(time.time())
            return None
        self._failures.pop(ip, None)
        return row

    def _sign(self, payload: str) -> str:
        return hmac.new(self.secret, payload.encode(), hashlib.sha256).hexdigest()

    def make_cookie(self, user_row: dict[str, Any]) -> str:
        exp = int(time.time() + self.ctx.settings.server.session_days * 86400)
        nonce = secrets.token_hex(8)
        marker = user_row["pw_hash"][-16:]
        payload = f"{user_row['id']}.{exp}.{nonce}"
        return f"{payload}.{self._sign(payload + '.' + marker)}"

    async def user_from_cookie(self, value: str | None) -> dict[str, Any] | None:
        if not value:
            return None
        try:
            uid_s, exp_s, nonce, sig = value.split(".")
            uid, exp = int(uid_s), int(exp_s)
        except ValueError:
            return None
        if exp < time.time():
            return None
        row = await self.db.fetchone("SELECT * FROM users WHERE id=?", (uid,))
        if row is None or row["disabled"]:
            return None
        expected = self._sign(f"{uid}.{exp}.{nonce}.{row['pw_hash'][-16:]}")
        if not hmac.compare_digest(expected, sig):
            return None
        return {k: row[k] for k in ("id", "username", "role")}

    # ------------------------------------------------------------- API keys
    def _config_keys(self) -> list[ApiKeySettings]:
        """config.yaml içindeki api_keys; dosya değişince yeniden okunur (yeniden başlatma gerekmez)."""
        path = self.ctx.data_dir / "config.yaml"
        try:
            mtime = path.stat().st_mtime
        except OSError:
            return list(self.ctx.settings.api_keys)
        if self._keys_mtime != mtime:
            try:
                self._keys = Settings.load(path).api_keys
            except Exception as exc:  # bozuk config: önceki listeyle devam et
                log.error("config.yaml okunamadı, API anahtarları güncellenmedi: %s", exc)
                if self._keys_mtime is None:
                    self._keys = list(self.ctx.settings.api_keys)
            self._keys_mtime = mtime
        return self._keys

    @staticmethod
    def _matches(entry: ApiKeySettings, raw: str, digest: str) -> bool:
        if entry.key_sha256:
            return hmac.compare_digest(entry.key_sha256.lower(), digest)
        if entry.key_env:
            val = os.environ.get(entry.key_env)
            return bool(val) and hmac.compare_digest(val, raw)
        if entry.key:
            return hmac.compare_digest(entry.key, raw)
        return False

    async def from_api_key(self, raw: str | None) -> tuple[dict[str, Any], dict[str, Any]] | None:
        if not raw:
            return None
        digest = hashlib.sha256(raw.encode()).hexdigest()
        for entry in self._config_keys():
            if not self._matches(entry, raw, digest):
                continue
            user = await self.db.fetchone("SELECT id, username, role, disabled FROM users WHERE username=?", (entry.user,))
            if user is None or user["disabled"]:
                log.warning("API anahtarı '%s' için kullanıcı yok ya da pasif: %s", entry.name, entry.user)
                return None
            return {k: user[k] for k in ("id", "username", "role")}, {"name": entry.name, "mode": entry.mode}
        return None


def new_api_key() -> tuple[str, str]:
    """(anahtar, sha256) üretir."""
    raw = "hk_" + secrets.token_urlsafe(32)
    return raw, hashlib.sha256(raw.encode()).hexdigest()


async def apply(ctx, config) -> None:
    await ctx.db.executescript(SCHEMA)
    secret = load_secret(ctx.data_dir / "secret.key")
    await ctx.provide("auth", Auth(ctx, ctx.db, secret))
