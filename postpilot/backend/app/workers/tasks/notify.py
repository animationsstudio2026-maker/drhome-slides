from __future__ import annotations

import uuid
from typing import Any

from app.db import session as db_session
from app.db.models import NotificationChannel
from app.workers.celery_app import celery_app


@celery_app.task(
    name="notify.deliver",
    autoretry_for=(Exception,),
    retry_backoff=30,
    retry_backoff_max=900,
    max_retries=4,
)
def deliver_task(channel_id: str, msg: dict[str, Any]) -> bool:
    """Send one event to one channel; retried with backoff, then given up (last_error kept)."""
    from app.services.notify import deliver

    with db_session.get_sessionmaker()() as db:
        ch = db.get(NotificationChannel, uuid.UUID(channel_id))
        if ch is None or not ch.active:
            return False
        deliver(db, ch, msg)
        return True
