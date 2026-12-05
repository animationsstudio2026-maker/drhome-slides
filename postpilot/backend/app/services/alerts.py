"""Exception alerts: email the workspace owners, once per dedupe key per day, and audit it.

Every alert also fans out to the workspace's notification channels (Slack, Discord, email,
signed webhooks) that subscribe to its event.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.logging import get_logger
from app.core.timeutil import utcnow
from app.db.models import Membership, User, Workspace
from app.notify.email import send_email
from app.services import audit
from app.services.system import get_state, set_state

log = get_logger(__name__)
DEDUPE_WINDOW = timedelta(hours=24)


def owners(db: Session, ws_id: uuid.UUID) -> list[str]:
    return list(
        db.scalars(
            select(User.email)
            .join(Membership, Membership.user_id == User.id)
            .where(
                Membership.workspace_id == ws_id,
                Membership.role == "owner",
                User.is_active.is_(True),
            )
        )
    )


def alert(
    db: Session,
    ws: Workspace,
    event: str,
    subject: str,
    body: str,
    *,
    dedupe: str | None = None,
) -> bool:
    """Send unless the same (event, dedupe) went out in the last 24 h. Returns True if sent."""
    key = f"alert:{ws.id}:{event}:{dedupe or subject}"[:120]
    last = get_state(db, key)
    now = utcnow()
    if last and now - datetime.fromisoformat(last["at"]) < DEDUPE_WINDOW:
        return False
    set_state(db, key, {"at": now.isoformat()})
    link = f"{get_settings().web_base_url.rstrip('/')}"
    for to in owners(db, ws.id):
        try:
            send_email(to, f"[PostPilot] {subject}", f"{body}\n\n{link}\n")
        except Exception as exc:  # an email outage must never break publishing
            log.warning("alert.email_failed", to=to, error=str(exc))
    from app.services import notify

    notify.fanout(db, ws, event, subject, body, {"dedupe": dedupe} if dedupe else None)
    audit.record(
        db,
        audit.Actor.system("alerts"),
        f"alert.{event}",
        workspace_id=ws.id,
        after={"subject": subject, "body": body[:500]},
    )
    return True
