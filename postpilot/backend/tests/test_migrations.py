from __future__ import annotations

import os

import pytest
from alembic.config import Config
from sqlalchemy import create_engine, text

from alembic import command

PG = os.environ.get("TEST_MIGRATIONS_URL")


@pytest.mark.skipif(not PG, reason="set TEST_MIGRATIONS_URL to an empty Postgres database")
def test_upgrade_downgrade_and_append_only_trigger() -> None:
    assert PG
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", PG)
    command.downgrade(cfg, "base")
    command.upgrade(cfg, "head")
    eng = create_engine(PG)
    with eng.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO audit_log (id, actor_type, action, at) "
                "VALUES (gen_random_uuid(), 'system', 'test', now())"
            )
        )
    with pytest.raises(Exception, match="append-only"), eng.begin() as conn:
        conn.execute(text("UPDATE audit_log SET action = 'x'"))
    with pytest.raises(Exception, match="append-only"), eng.begin() as conn:
        conn.execute(text("DELETE FROM audit_log"))
    command.downgrade(cfg, "base")
    command.upgrade(cfg, "head")
