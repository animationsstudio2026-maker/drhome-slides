"""Test fixtures.

Default: in-memory SQLite (fast). Set TEST_DATABASE_URL to run the same suite on Postgres
(CI does this). Platform APIs are never called for real.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

os.environ.setdefault("APP_ENV", "test")
os.environ.setdefault("SECRET_KEY", "test-secret-key-0123456789")
os.environ["DATABASE_URL"] = os.environ.get("TEST_DATABASE_URL", "sqlite://")
os.environ.setdefault("REDIS_URL", "redis://localhost:1/0")  # unreachable on purpose
os.environ.setdefault("OWNER_EMAIL", "")
os.environ.setdefault("OWNER_PASSWORD", "")
os.environ.setdefault("SMTP_HOST", "")
# Renditions are off by default in tests (speed); tests/test_media_pipeline.py turns them on.
os.environ.setdefault("MEDIA_AUTO_FIX", "false")
os.environ.setdefault("FFMPEG_PRESET", "veryfast")  # ultrafast drops the High profile

from collections.abc import Iterator
from dataclasses import dataclass

import pyotp
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

import app.db.models  # noqa: F401
from app.core.config import get_settings
from app.core.ratelimit import RateLimiter
from app.db import session as db_session
from app.db.base import Base
from app.main import create_app
from app.notify import email as email_mod
from app.services.bootstrap import create_owner

TEST_URL = os.environ["DATABASE_URL"]
IS_PG = TEST_URL.startswith("postgresql")


def _engine():  # type: ignore[no-untyped-def]
    if IS_PG:
        return db_session.make_engine(TEST_URL)
    return create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )


ENGINE = _engine()
SessionLocal = sessionmaker(bind=ENGINE, expire_on_commit=False)


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    if IS_PG:
        return
    skip = pytest.mark.skip(reason="needs TEST_DATABASE_URL (Postgres)")
    for item in items:
        if "pg" in item.keywords:
            item.add_marker(skip)


@pytest.fixture(autouse=True)
def _schema() -> Iterator[None]:
    get_settings.cache_clear()
    if IS_PG:
        Base.metadata.create_all(ENGINE)
        yield
        with ENGINE.begin() as conn:
            names = ", ".join(f'"{t.name}"' for t in Base.metadata.sorted_tables)
            conn.execute(text(f"TRUNCATE {names} RESTART IDENTITY CASCADE"))
    else:
        Base.metadata.create_all(ENGINE)
        yield
        Base.metadata.drop_all(ENGINE)
    email_mod.OUTBOX.clear()


@pytest.fixture(autouse=True)
def _wire(monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory) -> None:
    """Workers and services open sessions through db_session.get_sessionmaker(); point it at the
    test engine. Media goes to a per-test folder. Mock ledger starts empty."""
    from app.platforms.mock import MockAdapter

    monkeypatch.setattr(db_session, "get_sessionmaker", lambda: SessionLocal)
    monkeypatch.setenv("MEDIA_ROOT", str(tmp_path_factory.mktemp("media")))
    get_settings.cache_clear()
    MockAdapter.reset()


@pytest.fixture(scope="session")
def sample_video(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A 4-second 360x640 H.264 clip made with ffmpeg (bytes-only stand-in if ffmpeg is missing)."""
    out = tmp_path_factory.mktemp("clips") / "short.mp4"
    exe = shutil.which("ffmpeg")
    if exe:
        subprocess.run(  # noqa: S603
            [
                exe,
                "-y",
                "-loglevel",
                "error",
                "-f",
                "lavfi",
                "-i",
                "testsrc=size=360x640:rate=30",
                "-f",
                "lavfi",
                "-i",
                "sine=frequency=440:sample_rate=48000",
                "-t",
                "4",  # Instagram and TikTok need at least 3 s
                "-c:v",
                "libx264",
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "aac",
                "-shortest",
                str(out),
            ],
            check=True,
        )
    else:
        out.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 2048)
    return out


@pytest.fixture
def db() -> Iterator[Session]:
    s = SessionLocal()
    try:
        yield s
    finally:
        s.close()


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    monkeypatch.setattr(db_session, "get_sessionmaker", lambda: SessionLocal)
    app = create_app(limiter=RateLimiter(None))

    def _get_db() -> Iterator[Session]:
        s = SessionLocal()
        try:
            yield s
        finally:
            s.close()

    app.dependency_overrides[db_session.get_db] = _get_db
    with TestClient(app, base_url="http://testserver") as c:
        yield c


@dataclass
class Owner:
    email: str
    password: str
    user_id: str
    workspace_id: str
    totp_secret: str | None = None

    def code(self) -> str:
        assert self.totp_secret
        return pyotp.TOTP(self.totp_secret).now()


PASSWORD = "correct-horse-battery"


@pytest.fixture
def owner(db: Session) -> Owner:
    user, ws = create_owner(db, "owner@example.com", PASSWORD)
    return Owner("owner@example.com", PASSWORD, str(user.id), str(ws.id))


def login(client: TestClient, email: str, password: str = PASSWORD) -> dict[str, str]:
    r = client.post("/api/v1/auth/login", json={"email": email, "password": password})
    assert r.status_code == 200, r.text
    body = r.json()
    assert not body["two_factor_required"]
    return {"x-csrf-token": body["csrf_token"]}


def enable_2fa(client: TestClient, headers: dict[str, str], who: Owner) -> list[str]:
    r = client.post("/api/v1/auth/2fa/setup", headers=headers)
    assert r.status_code == 200, r.text
    who.totp_secret = r.json()["secret"]
    r = client.post("/api/v1/auth/2fa/enable", json={"code": who.code()}, headers=headers)
    assert r.status_code == 200, r.text
    codes: list[str] = r.json()["recovery_codes"]
    return codes


@pytest.fixture
def owner_client(client: TestClient, owner: Owner) -> tuple[TestClient, dict[str, str], Owner]:
    """Signed-in owner with 2FA enabled (fully authorized)."""
    headers = login(client, owner.email)
    enable_2fa(client, headers, owner)
    return client, headers, owner
