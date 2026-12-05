from __future__ import annotations

from typing import Any

from sqlalchemy import select

from app.db import session as db_session
from app.db.models import Workspace
from app.services import scheduling
from app.workers.celery_app import celery_app


@celery_app.task(name="schedule.coverage")
def coverage_task() -> dict[str, Any]:
    """Hourly: every workspace's next week vs its daily minimums (fill, then alert)."""
    out: dict[str, Any] = {}
    with db_session.get_sessionmaker()() as db:
        for ws in db.scalars(select(Workspace)):
            out[str(ws.id)] = scheduling.check_coverage(db, ws)
            db.commit()
    return out
