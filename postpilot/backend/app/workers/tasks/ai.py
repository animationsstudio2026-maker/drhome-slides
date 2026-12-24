from __future__ import annotations

from app.db import session as db_session
from app.services import ai
from app.workers.celery_app import celery_app


@celery_app.task(name="ai.autocaption")
def autocaption() -> dict[str, int]:
    """Every 2 min: posts that arrived without any caption get AI captions (autopilot step)."""
    with db_session.get_sessionmaker()() as db:
        return ai.autocaption_pending(db)
