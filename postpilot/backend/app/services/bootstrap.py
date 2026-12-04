"""Create the first owner + workspace from OWNER_EMAIL/OWNER_PASSWORD when the DB has no users."""

from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.logging import get_logger
from app.db.models import User, Workspace
from app.services import audit
from app.services.auth import create_user
from app.services.workspaces import create_workspace

log = get_logger(__name__)


def create_owner(
    db: Session,
    email: str,
    password: str,
    workspace_name: str = "My Workspace",
    timezone: str | None = None,
) -> tuple[User, Workspace]:
    user = create_user(db, email, password)
    ws = create_workspace(db, user, workspace_name, timezone)
    audit.record(
        db,
        audit.Actor.system("bootstrap"),
        "user.owner_created",
        workspace_id=ws.id,
        entity_type="user",
        entity_id=user.id,
        after={"email": user.email},
    )
    db.commit()
    return user, ws


def bootstrap_from_env(db: Session) -> bool:
    s = get_settings()
    if not (s.owner_email and s.owner_password):
        return False
    if db.scalar(select(func.count()).select_from(User)):
        return False
    create_owner(db, s.owner_email, s.owner_password)
    log.info("bootstrap.owner_created", email=s.owner_email)
    return True
