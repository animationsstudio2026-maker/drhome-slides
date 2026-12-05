"""Backup -> restore round trip with the real scripts (Postgres only; skipped on SQLite)."""
# ruff: noqa: S603, S607  (runs our own scripts with fixed arguments)

from __future__ import annotations

import os
import shutil
import subprocess
import uuid
from pathlib import Path

import pytest
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from app.db.models import AuditLog, Post, Publication, SocialAccount, User
from app.services import accounts
from app.services.audit import Actor
from app.services.bootstrap import create_owner

DEPLOY = Path(__file__).resolve().parents[2] / "deploy"
TEST_URL = os.environ.get("TEST_DATABASE_URL", "")

pytestmark = pytest.mark.skipif(
    not TEST_URL.startswith("postgresql") or not shutil.which("pg_dump"),
    reason="needs Postgres (TEST_DATABASE_URL) and pg_dump/pg_restore",
)


def _libpq(url: str) -> str:
    u = make_url(url).set(drivername="postgresql")
    return u.render_as_string(hide_password=False)


def _fresh_db(name: str) -> str:
    admin = create_engine(make_url(TEST_URL).set(database="postgres"), isolation_level="AUTOCOMMIT")
    with admin.connect() as c:
        c.execute(text(f'DROP DATABASE IF EXISTS "{name}"'))
        c.execute(text(f'CREATE DATABASE "{name}"'))
    admin.dispose()
    return make_url(TEST_URL).set(database=name).render_as_string(hide_password=False)


def _counts(url: str) -> dict[str, int]:
    eng = create_engine(url)
    with Session(eng) as db:
        out = {
            m.__tablename__: int(db.scalar(select(func.count()).select_from(m)) or 0)
            for m in (User, SocialAccount, Post, Publication, AuditLog)
        }
    eng.dispose()
    return out


def test_backup_restore_round_trip(tmp_path: Path) -> None:
    src = _fresh_db(f"pp_bk_src_{uuid.uuid4().hex[:6]}")
    dst = _fresh_db(f"pp_bk_dst_{uuid.uuid4().hex[:6]}")
    env = {**os.environ, "DATABASE_URL": src}
    backend = Path(__file__).resolve().parents[1]
    mig = subprocess.run(
        [str(backend / ".venv/bin/alembic"), "upgrade", "head"],
        cwd=backend,
        env=env,
        capture_output=True,
        text=True,
    )
    assert mig.returncode == 0, mig.stderr[-2000:]
    eng = create_engine(src)
    with Session(eng) as db:
        _, ws = create_owner(db, "backup@example.com", "correct-horse-battery")
        acct = accounts.create_demo_account(db, ws, "youtube", Actor.system("test"))
        acct.access_token = "secret-platform-token"  # stored encrypted
        db.commit()
        acct_id = acct.id
    eng.dispose()

    media = tmp_path / "media"
    (media / "ws").mkdir(parents=True)
    (media / "ws" / "clip.mp4").write_bytes(b"video-bytes")
    out = subprocess.run(
        ["bash", str(DEPLOY / "backup.sh"), str(tmp_path / "backups")],
        env={**os.environ, "PGURL": _libpq(src), "MEDIA_DIR": str(media)},
        check=True,
        capture_output=True,
        text=True,
    )
    bdir = Path(out.stdout.strip().splitlines()[-1])
    assert (bdir / "db.dump").stat().st_size > 0 and (bdir / "media.tgz").exists()
    assert "db.dump" in (bdir / "MANIFEST").read_text()

    restored_media = tmp_path / "restored"
    subprocess.run(
        ["bash", str(DEPLOY / "restore.sh"), str(bdir), "--yes"],
        env={**os.environ, "PGURL": _libpq(dst), "MEDIA_DIR": str(restored_media)},
        check=True,
        capture_output=True,
        text=True,
    )
    assert _counts(dst) == _counts(src)
    eng = create_engine(dst)
    with Session(eng) as db:
        a = db.get(SocialAccount, acct_id)
        assert a is not None and a.access_token == "secret-platform-token"
        assert db.scalar(text("SELECT version_num FROM alembic_version"))
    eng.dispose()
    assert (restored_media / "ws" / "clip.mp4").read_bytes() == b"video-bytes"

    # A damaged backup is refused before anything is touched.
    with (bdir / "db.dump").open("ab") as f:
        f.write(b"x")
    bad = subprocess.run(
        ["bash", str(DEPLOY / "restore.sh"), str(bdir), "--yes"],
        env={**os.environ, "PGURL": _libpq(dst)},
        capture_output=True,
        text=True,
    )
    assert bad.returncode != 0 and "checksum" in bad.stderr
