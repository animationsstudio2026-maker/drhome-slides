from __future__ import annotations

import re
import uuid
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.errors import Problem
from app.db.models import Membership, Role, User, Workspace

DEFAULT_GUARDRAILS = {
    "daily_minimum": {"youtube": 3, "instagram": 3, "tiktok": 3},
    "warn_above": {"youtube": 5, "instagram": 5, "tiktok": 5},
    "low_runway_days": 3,
    "missed_slot_grace_minutes": 60,
}


def validate_timezone(tz: str) -> str:
    try:
        ZoneInfo(tz)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise Problem(
            422,
            "invalid_timezone",
            f"unknown time zone: {tz}",
            hint="use an IANA name like America/Los_Angeles",
        ) from exc
    return tz


def _slugify(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "workspace"
    return slug[:100]


def unique_slug(db: Session, name: str) -> str:
    base = _slugify(name)
    slug, n = base, 1
    while db.scalar(select(func.count()).select_from(Workspace).where(Workspace.slug == slug)):
        n += 1
        slug = f"{base}-{n}"
    return slug


def create_workspace(db: Session, owner: User, name: str, timezone: str | None = None) -> Workspace:
    ws = Workspace(
        name=name.strip(),
        slug=unique_slug(db, name),
        timezone=validate_timezone(timezone or get_settings().default_timezone),
        guardrails=dict(DEFAULT_GUARDRAILS),
    )
    db.add(ws)
    db.flush()
    db.add(Membership(user_id=owner.id, workspace_id=ws.id, role=Role.OWNER.value))
    db.flush()
    return ws


def get_membership(db: Session, user_id: uuid.UUID, ws_id: uuid.UUID) -> Membership | None:
    return db.scalar(
        select(Membership).where(Membership.user_id == user_id, Membership.workspace_id == ws_id)
    )


def owner_count(db: Session, ws_id: uuid.UUID) -> int:
    return int(
        db.scalar(
            select(func.count())
            .select_from(Membership)
            .where(Membership.workspace_id == ws_id, Membership.role == Role.OWNER.value)
        )
        or 0
    )
