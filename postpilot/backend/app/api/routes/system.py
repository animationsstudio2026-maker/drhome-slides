from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.api.deps import WorkspaceContext, require
from app.api.schemas import KillSwitchIn
from app.core.config import get_settings
from app.core.errors import Problem
from app.core.timeutil import utcnow
from app.db.session import get_db
from app.permissions import Perm
from app.services import audit
from app.services.system import KILL_SWITCH, global_kill_switch, set_state

router = APIRouter(prefix="/system", tags=["system"])


@router.get("/status")
def status(
    ctx: WorkspaceContext = Depends(require(Perm.WORKSPACE_READ)), db: Session = Depends(get_db)
) -> dict[str, Any]:
    return {
        "mode": get_settings().postpilot_mode,
        "kill_switch": {"global": global_kill_switch(db), "workspace": ctx.workspace.kill_switch},
        "workspace": {
            "id": str(ctx.workspace.id),
            "name": ctx.workspace.name,
            "timezone": ctx.workspace.timezone,
        },
    }


@router.post("/kill-switch")
def set_global_kill_switch(
    body: KillSwitchIn,
    ctx: WorkspaceContext = Depends(require(Perm.KILL_SWITCH)),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    if get_settings().kill_switch and not body.enabled:
        raise Problem(409, "kill_switch_env", "KILL_SWITCH=true in .env; change it there")
    set_state(
        db,
        KILL_SWITCH,
        {
            "enabled": body.enabled,
            "reason": body.reason,
            "by": ctx.user.email,
            "at": utcnow().isoformat(),
        },
    )
    audit.record(
        db,
        ctx.actor,
        "system.kill_switch",
        workspace_id=ctx.workspace.id,
        after={"enabled": body.enabled, "reason": body.reason},
    )
    db.commit()
    return global_kill_switch(db)
