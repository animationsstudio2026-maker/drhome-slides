from __future__ import annotations

from typing import Any

from app.db import session as db_session
from app.services import analytics
from app.workers.celery_app import celery_app


@celery_app.task(name="analytics.sync")
def sync() -> dict[str, Any]:
    """Every 10 min: read metrics for publications that are due (+1h/+24h/+7d/+30d/weekly)."""
    with db_session.get_sessionmaker()() as db:
        analytics.backfill_schedule(db)
        return analytics.sync_due(db)


@celery_app.task(name="analytics.snapshot")
def snapshot() -> int:
    """Daily: follower counts and totals per account, for trends."""
    with db_session.get_sessionmaker()() as db:
        return analytics.snapshot_accounts(db)


@celery_app.task(name="analytics.weekly")
def weekly() -> int:
    """Hourly: the Monday-morning summary email (once per workspace and week)."""
    with db_session.get_sessionmaker()() as db:
        return analytics.send_weekly(db)
