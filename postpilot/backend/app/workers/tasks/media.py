from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any

from sqlalchemy import select

from app.core.timeutil import utcnow
from app.db import session as db_session
from app.db.models import ACTIVE_PUB_STATES, Publication
from app.services import imports
from app.services.publisher import prepare_media
from app.workers.celery_app import celery_app


@celery_app.task(name="media.watch")
def watch_task() -> dict[str, Any]:
    """Every minute: import new files from watch folders and queue them."""
    with db_session.get_sessionmaker()() as db:
        return imports.scan_all(db)


@celery_app.task(name="media.prepare")
def prepare_task(pub_ids: list[str] | None = None, hours: float = 6.0) -> int:
    """Make renditions ahead of time: the given publications, or everything due within `hours`."""
    with db_session.get_sessionmaker()() as db:
        q = select(Publication).where(Publication.state.in_(ACTIVE_PUB_STATES))
        if pub_ids:
            q = q.where(Publication.id.in_([uuid.UUID(p) for p in pub_ids]))
        else:
            q = q.where(Publication.scheduled_at <= utcnow() + timedelta(hours=hours))
        pubs = list(db.scalars(q.order_by(Publication.scheduled_at).limit(200)))
        for p in pubs:
            prepare_media(db, p)
        return len(pubs)


@celery_app.task(name="media.retention")
def retention_task() -> dict[str, Any]:
    """Daily: delete files of long-finished posts when MEDIA_RETENTION_DAYS is set."""
    from app.services import retention

    with db_session.get_sessionmaker()() as db:
        return retention.purge(db)
