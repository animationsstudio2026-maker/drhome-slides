from __future__ import annotations

import base64
import uuid
from datetime import datetime

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import WorkspaceContext, require
from app.api.schemas import AuditOut, Page
from app.core.errors import Problem
from app.db.models import AuditLog
from app.db.session import get_db
from app.permissions import Perm

router = APIRouter(prefix="/audit-log", tags=["audit"])


def _encode(at: datetime, id_: str) -> str:
    return base64.urlsafe_b64encode(f"{at.isoformat()}|{id_}".encode()).decode()


def _decode(cursor: str) -> tuple[datetime, uuid.UUID]:
    try:
        at, id_ = base64.urlsafe_b64decode(cursor.encode()).decode().split("|", 1)
        return datetime.fromisoformat(at), uuid.UUID(id_)
    except Exception as exc:
        raise Problem(422, "invalid_cursor", "cursor is invalid") from exc


@router.get("", response_model=Page[AuditOut])
def list_audit(
    cursor: str | None = None,
    limit: int = Query(default=50, ge=1, le=500),
    action: str | None = None,
    entity_type: str | None = None,
    entity_id: str | None = None,
    actor_type: str | None = None,
    ctx: WorkspaceContext = Depends(require(Perm.AUDIT_READ)),
    db: Session = Depends(get_db),
) -> Page[AuditOut]:
    q = select(AuditLog).where(AuditLog.workspace_id == ctx.workspace.id)
    if action:
        q = q.where(AuditLog.action.startswith(action))
    if entity_type:
        q = q.where(AuditLog.entity_type == entity_type)
    if entity_id:
        q = q.where(AuditLog.entity_id == entity_id)
    if actor_type:
        q = q.where(AuditLog.actor_type == actor_type)
    if cursor:
        at, id_ = _decode(cursor)
        q = q.where((AuditLog.at < at) | ((AuditLog.at == at) & (AuditLog.id < id_)))
    rows = list(db.scalars(q.order_by(AuditLog.at.desc(), AuditLog.id.desc()).limit(limit + 1)))
    nxt = _encode(rows[limit - 1].at, str(rows[limit - 1].id)) if len(rows) > limit else None
    return Page[AuditOut](items=[AuditOut.model_validate(r) for r in rows[:limit]], next_cursor=nxt)
