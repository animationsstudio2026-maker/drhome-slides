"""Global switches and heartbeats stored in app_state."""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.timeutil import utcnow
from app.db.models import AppState

KILL_SWITCH = "kill_switch"


def get_state(db: Session, key: str, default: Any = None) -> Any:
    row = db.get(AppState, key)
    return default if row is None else row.value


def set_state(db: Session, key: str, value: Any) -> None:
    row = db.get(AppState, key)
    if row is None:
        db.add(AppState(key=key, value=value))
    else:
        row.value = value
        row.updated_at = utcnow()


def global_kill_switch(db: Session) -> dict[str, Any]:
    """Env KILL_SWITCH=true always wins; otherwise the DB flag toggled from the UI/API."""
    if get_settings().kill_switch:
        return {"enabled": True, "source": "env", "reason": "KILL_SWITCH=true in .env"}
    state = get_state(db, KILL_SWITCH) or {}
    return {"enabled": bool(state.get("enabled")), "source": "db", **state}


def heartbeat(db: Session, name: str) -> None:
    set_state(db, f"heartbeat:{name}", {"at": utcnow().isoformat()})
