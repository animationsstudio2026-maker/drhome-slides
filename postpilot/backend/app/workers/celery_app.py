"""Celery app. The DB is the source of truth; Redis only delivers work (see PLAN.md 4.2)."""

from __future__ import annotations

from celery import Celery

from app.core.config import get_settings

QUEUES = ("dispatch", "publish", "media", "ai", "analytics", "ingest", "notify", "default")


def make_celery() -> Celery:
    s = get_settings()
    app = Celery("postpilot", broker=s.redis_url, backend=None, include=["app.workers.tasks"])
    app.conf.update(
        task_acks_late=True,
        task_reject_on_worker_lost=True,
        worker_prefetch_multiplier=1,
        task_default_queue="default",
        task_serializer="json",
        accept_content=["json"],
        timezone="UTC",
        enable_utc=True,
        broker_transport_options={"visibility_timeout": 6 * 3600},
        broker_connection_retry_on_startup=True,
        task_always_eager=s.app_env == "test",
        task_routes={
            "publish.*": {"queue": "publish"},
            "schedule.*": {"queue": "default"},
            "media.*": {"queue": "media"},
            "system.*": {"queue": "default"},
            "notify.*": {"queue": "default"},
            "ai.*": {"queue": "media"},
            "analytics.*": {"queue": "default"},
        },
        beat_schedule={
            "heartbeat-beat": {"task": "system.beat_heartbeat", "schedule": 30.0},
            "dispatch": {
                "task": "publish.dispatch",
                "schedule": s.dispatcher_interval_s,
                "options": {"queue": "dispatch", "expires": s.dispatcher_interval_s},
            },
            # Daily minimum: fill short days in the next week from the backlog, else alert.
            "coverage": {"task": "schedule.coverage", "schedule": 3600.0},
            # Autopilot: posts that arrive without captions get AI captions.
            "autocaption": {"task": "ai.autocaption", "schedule": 120.0},
            "media-retention": {
                "task": "media.retention",
                "schedule": 86400.0,
                "options": {"queue": "media"},
            },
            "metrics-sync": {"task": "analytics.sync", "schedule": 600.0},
            "account-snapshot": {"task": "analytics.snapshot", "schedule": 86400.0},
            "weekly-summary": {"task": "analytics.weekly", "schedule": 3600.0},
            # Keep long-lived tokens (Instagram: 60 days) alive even for quiet accounts.
            "refresh-tokens": {"task": "system.refresh_tokens", "schedule": 6 * 3600.0},
            # Watch folders: new files become posts and go into the queue, no clicks.
            "watch": {
                "task": "media.watch",
                "schedule": s.watch_interval_s,
                "options": {"queue": "media", "expires": s.watch_interval_s},
            },
            # Render media for posts due in the next 6 hours, so publishing never waits on ffmpeg.
            "prepare": {
                "task": "media.prepare",
                "schedule": 600.0,
                "options": {"queue": "media", "expires": 600.0},
            },
        },
    )
    return app


celery_app = make_celery()
