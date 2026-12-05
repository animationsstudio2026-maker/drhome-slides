from __future__ import annotations

from celery.signals import heartbeat_sent, worker_ready

from app.db.session import get_sessionmaker
from app.services.system import heartbeat
from app.workers.celery_app import celery_app


def _beat(name: str) -> None:
    with get_sessionmaker()() as db:
        heartbeat(db, name)
        db.commit()


@celery_app.task(name="system.beat_heartbeat")
def beat_heartbeat() -> None:
    """Runs on a worker every 30 s from beat: proves beat -> broker -> worker -> DB all work."""
    _beat("beat")
    _beat("worker")


@celery_app.task(name="system.refresh_tokens")
def refresh_tokens() -> dict[str, int]:
    """Daily: renew tokens that would otherwise expire (Instagram's last 60 days)."""
    from app.services.accounts import refresh_due

    with get_sessionmaker()() as db:
        return refresh_due(db)


@worker_ready.connect
def _on_ready(**_: object) -> None:
    _beat("worker")


@heartbeat_sent.connect
def _on_heartbeat(**_: object) -> None:  # pragma: no cover - fires inside a live worker
    _beat("worker")
