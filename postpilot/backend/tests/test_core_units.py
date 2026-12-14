from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pyotp
import pytest
from cryptography.fernet import Fernet

from app.core import crypto, security
from app.core.ids import short_id, uuid7
from app.core.logging import REDACTED, redact_processor
from app.core.ratelimit import RateLimiter
from app.permissions import ROLE_PERMS, Perm, perms_for


def test_uuid7_is_version_7_and_time_ordered() -> None:
    ids = [uuid7() for _ in range(200)]
    assert all(u.version == 7 for u in ids)
    assert all(u.variant == uuid.RFC_4122 for u in ids)
    ms = [u.int >> 80 for u in ids]
    assert ms == sorted(ms)
    assert len(short_id(ids[0])) == 12


def test_password_hash_roundtrip_and_dummy() -> None:
    h = security.hash_password("s3cret-password")
    assert security.verify_password(h, "s3cret-password")
    assert not security.verify_password(h, "wrong")
    assert not security.verify_password(None, "anything")


def test_totp_accepts_drift_and_blocks_replay() -> None:
    secret = security.new_totp_secret()
    now = datetime(2027, 1, 1, 12, 0, tzinfo=UTC)
    code = pyotp.TOTP(secret).at(now)
    step = security.verify_totp(secret, code, None, at=now)
    assert step is not None
    assert security.verify_totp(secret, code, step, at=now) is None  # replay
    prev = pyotp.TOTP(secret).at(now - timedelta(seconds=30))
    assert security.verify_totp(secret, prev, None, at=now) is not None  # drift
    old = pyotp.TOTP(secret).at(now - timedelta(minutes=5))
    assert security.verify_totp(secret, old, None, at=now) is None
    assert security.verify_totp(secret, "12345", None, at=now) is None


def test_recovery_codes_normalize() -> None:
    codes = security.new_recovery_codes()
    assert len(set(codes)) == 10
    assert security.normalize_recovery_code(codes[0].upper().replace("-", " ")) == codes[0]


def test_crypto_roundtrip_and_rotation(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.core.config import get_settings

    old, new = Fernet.generate_key().decode(), Fernet.generate_key().decode()
    monkeypatch.setenv("TOKEN_ENCRYPTION_KEYS", old)
    get_settings.cache_clear()
    crypto.reset_crypto_cache()
    ct = crypto.encrypt("refresh-token-value")
    assert ct != "refresh-token-value"
    monkeypatch.setenv("TOKEN_ENCRYPTION_KEYS", f"{new},{old}")
    get_settings.cache_clear()
    crypto.reset_crypto_cache()
    assert crypto.decrypt(ct) == "refresh-token-value"
    rotated = crypto.rotate(ct)
    monkeypatch.setenv("TOKEN_ENCRYPTION_KEYS", new)
    get_settings.cache_clear()
    crypto.reset_crypto_cache()
    assert crypto.decrypt(rotated) == "refresh-token-value"
    with pytest.raises(crypto.CryptoError):
        crypto.decrypt(ct)
    monkeypatch.delenv("TOKEN_ENCRYPTION_KEYS")
    get_settings.cache_clear()
    crypto.reset_crypto_cache()


def test_crypto_requires_keys_in_prod(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.core.config import get_settings

    monkeypatch.setenv("APP_ENV", "prod")
    monkeypatch.setenv("TOKEN_ENCRYPTION_KEYS", "")
    get_settings.cache_clear()
    crypto.reset_crypto_cache()
    with pytest.raises(crypto.CryptoError):
        crypto.encrypt("x")
    monkeypatch.setenv("APP_ENV", "test")
    get_settings.cache_clear()
    crypto.reset_crypto_cache()


def test_log_redaction() -> None:
    out = redact_processor(
        None,
        "info",
        {
            "event": "x",
            "access_token": "abc",
            "nested": {"Authorization": "Bearer y", "ok": 1},
            "items": [{"password": "p"}],
        },
    )
    assert out["access_token"] == REDACTED
    assert out["nested"]["Authorization"] == REDACTED and out["nested"]["ok"] == 1
    assert out["items"][0]["password"] == REDACTED


def test_memory_rate_limiter() -> None:
    rl = RateLimiter(None)
    results = [rl.hit("k", 3, 60) for _ in range(5)]
    assert [r.allowed for r in results] == [True, True, True, False, False]
    assert results[-1].retry_after_s > 0
    rl.reset("k")
    assert rl.hit("k", 3, 60).allowed


def test_redis_rate_limiter_with_fakeredis() -> None:
    import fakeredis

    rl = RateLimiter(fakeredis.FakeRedis(decode_responses=True))
    assert all(rl.hit("r", 2, 60).allowed for _ in range(2))
    assert not rl.hit("r", 2, 60).allowed


def test_permissions_matrix() -> None:
    assert ROLE_PERMS["owner"] == frozenset(Perm)  # type: ignore[index]
    assert Perm.KILL_SWITCH not in perms_for("editor")
    assert Perm.SCHEDULE_WRITE in perms_for("editor")
    assert Perm.APPROVE in perms_for("approver") and Perm.CONTENT_WRITE not in perms_for("approver")
    assert perms_for("viewer") == frozenset(
        {Perm.WORKSPACE_READ, Perm.ACCOUNTS_READ, Perm.CONTENT_READ, Perm.ANALYTICS_READ}
    )
    # scopes narrow, never widen
    assert perms_for("viewer", ["content:write"]) == frozenset()
    assert perms_for("owner", ["content:read", "bogus"]) == frozenset({Perm.CONTENT_READ})
    assert perms_for("owner", ["*"]) == frozenset(Perm)


def test_cors_origins_env_formats(monkeypatch):
    from app.core.config import Settings

    monkeypatch.setenv("CORS_ORIGINS", "http://a.com, http://b.com")
    assert Settings().cors_origins == ["http://a.com", "http://b.com"]
    monkeypatch.setenv("CORS_ORIGINS", '["http://c.com"]')
    assert Settings().cors_origins == ["http://c.com"]
