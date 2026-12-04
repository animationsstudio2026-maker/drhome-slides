"""Encryption for secrets at rest (OAuth tokens, webhook URLs, integration configs).

Keys come from TOKEN_ENCRYPTION_KEYS (comma-separated Fernet keys). The first key encrypts;
every key can decrypt, so keys can be rotated with `postpilot rotate-keys`.
"""

from __future__ import annotations

import base64
import hashlib
from functools import lru_cache

from cryptography.fernet import Fernet, InvalidToken, MultiFernet

from app.core.config import get_settings


class CryptoError(RuntimeError):
    pass


def generate_key() -> str:
    return Fernet.generate_key().decode()


def _dev_key(secret: str) -> bytes:
    # Deterministic key derived from SECRET_KEY, used only when no keys are configured outside prod.
    return base64.urlsafe_b64encode(hashlib.sha256(("pp-dev:" + secret).encode()).digest())


@lru_cache
def _fernet() -> MultiFernet:
    s = get_settings()
    keys = [k.strip() for k in s.token_encryption_keys.split(",") if k.strip()]
    if not keys:
        if s.app_env == "prod":
            raise CryptoError("TOKEN_ENCRYPTION_KEYS must be set in production")
        keys = [_dev_key(s.secret_key).decode()]
    return MultiFernet([Fernet(k.encode()) for k in keys])


def reset_crypto_cache() -> None:
    _fernet.cache_clear()


def encrypt(plaintext: str) -> str:
    return _fernet().encrypt(plaintext.encode()).decode()


def decrypt(ciphertext: str) -> str:
    try:
        return _fernet().decrypt(ciphertext.encode()).decode()
    except InvalidToken as exc:  # pragma: no cover - exercised via tests with wrong keys
        raise CryptoError("cannot decrypt value: wrong or rotated-out key") from exc


def rotate(ciphertext: str) -> str:
    """Re-encrypt with the current primary key."""
    return _fernet().rotate(ciphertext.encode()).decode()
