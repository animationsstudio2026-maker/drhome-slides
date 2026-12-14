from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.orm import Session

from app import __version__
from app.core.config import get_settings
from app.core.redis_client import get_redis
from app.core.timeutil import utcnow
from app.db.session import get_db
from app.services.system import get_state

router = APIRouter(tags=["health"])

HEARTBEAT_STALE = timedelta(minutes=3)


@router.get("/health")
def health() -> dict[str, str]:
    """Liveness: the process is up."""
    return {"status": "ok", "version": __version__}


def _heartbeat(db: Session, name: str) -> dict[str, Any]:
    state = get_state(db, f"heartbeat:{name}")
    if not state:
        return {"ok": False, "detail": "no heartbeat yet"}
    at = datetime.fromisoformat(state["at"])
    return {"ok": utcnow() - at < HEARTBEAT_STALE, "last": state["at"]}


@router.get("/health/ready")
def ready(db: Session = Depends(get_db)) -> JSONResponse:
    """Readiness: dependencies reachable. Workers/beat are reported but don't fail readiness."""
    checks: dict[str, Any] = {}
    try:
        db.execute(text("SELECT 1"))
        checks["database"] = {"ok": True}
    except Exception as exc:
        checks["database"] = {"ok": False, "detail": type(exc).__name__}
    try:
        get_redis().ping()
        checks["redis"] = {"ok": True}
    except Exception as exc:
        checks["redis"] = {"ok": False, "detail": type(exc).__name__}
    if checks["database"]["ok"]:
        checks["worker"] = _heartbeat(db, "worker")
        checks["beat"] = _heartbeat(db, "beat")
    required_ok = checks["database"]["ok"] and checks["redis"]["ok"]
    body = {
        "status": "ready" if required_ok else "not_ready",
        "mode": get_settings().postpilot_mode,
        "checks": checks,
    }
    return JSONResponse(body, status_code=200 if required_ok else 503)
