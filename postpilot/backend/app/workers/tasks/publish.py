from __future__ import annotations

from typing import Any

from app.services import publisher
from app.services.system import heartbeat
from app.workers.celery_app import celery_app


@celery_app.task(name="publish.execute", acks_late=True)
def publish_task(publication_id: str) -> dict[str, Any]:
    out = publisher.execute(publication_id)
    return {"publication_id": out.publication_id, "result": out.result}


@celery_app.task(name="publish.followup", acks_late=True)
def followup_task(publication_id: str) -> str:
    return publisher.run_followup(publication_id)


@celery_app.task(name="publish.dispatch")
def dispatch_task() -> int:
    """Beat tick: enqueue every due publication (the DB is the source of truth)."""
    from app.db import session as db_session

    n = publisher.dispatch_once()
    with db_session.get_sessionmaker()() as db:
        heartbeat(db, "dispatcher")
        db.commit()
    return n
