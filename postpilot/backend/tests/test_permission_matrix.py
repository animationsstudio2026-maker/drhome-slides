"""Every permission-guarded route x every non-owner role: 403 exactly when the role lacks it."""

from __future__ import annotations

import re
import uuid
from typing import Any

from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.security import hash_password
from app.db.models import Membership, Role, TokenKind, User, Workspace
from app.main import create_app
from app.permissions import ALL, ROLE_PERMS, Perm
from app.services.tokens import create_token


def _perms(dependant: Any) -> set[Perm]:
    found: set[Perm] = set()
    for d in dependant.dependencies:
        found |= set(getattr(d.call, "required_perms", ()))
        found |= _perms(d)
    return found


def _walk(routes: list[Any], prefix: str = "") -> list[tuple[str, APIRoute]]:
    """APIRoutes with their full path (newer FastAPI keeps included routers nested)."""
    out: list[tuple[str, APIRoute]] = []
    for r in routes:
        if isinstance(r, APIRoute):
            out.append((prefix + r.path, r))
        elif hasattr(r, "original_router"):
            inc = getattr(r, "include_context", None)
            out += _walk(r.original_router.routes, prefix + (getattr(inc, "prefix", "") or ""))
    return out


def guarded_routes() -> list[tuple[str, str, set[Perm]]]:
    out = []
    for path, r in _walk(create_app().routes):
        perms = _perms(r.dependant)
        if perms:
            for m in sorted(r.methods - {"HEAD", "OPTIONS"}):
                out.append((m, path, perms))
    return out


def test_owner_has_everything_and_most_routes_are_guarded() -> None:
    assert ROLE_PERMS[Role.OWNER] == ALL
    routes = guarded_routes()
    assert len(routes) > 60
    paths = {p for _, p, _ in routes}
    for must in (
        "/api/v1/posts",
        "/api/v1/schedule",
        "/api/v1/analytics/overview",
        "/api/v1/notification-channels",
        "/api/v1/accounts/{account_id}",
        "/api/v1/evergreen-rules",
        "/api/v1/oauth2/authorize",
    ):
        assert must in paths, must


def test_matrix(owner_client: Any, db: Session) -> None:
    client: TestClient = owner_client[0]
    o = owner_client[2]
    ws = db.get(Workspace, uuid.UUID(o.workspace_id))
    assert ws is not None
    tokens: dict[Role, str] = {}
    for role in (Role.EDITOR, Role.APPROVER, Role.VIEWER):
        u = User(
            email=f"{role.value}@example.com", password_hash=hash_password("x" * 16), is_active=True
        )
        db.add(u)
        db.flush()
        db.add(Membership(user_id=u.id, workspace_id=ws.id, role=role.value))
        raw, _ = create_token(db, u, ws, f"{role.value}-token", TokenKind.PERSONAL)
        tokens[role] = raw
    db.commit()

    checked = 0
    for method, path, perms in guarded_routes():
        url = re.sub(r"\{[^}]+\}", str(uuid.uuid4()), path)
        if "{ws_id}" in path:
            url = path.replace("{ws_id}", o.workspace_id)
            url = re.sub(r"\{[^}]+\}", str(uuid.uuid4()), url)
        for role, raw in tokens.items():
            allowed = perms <= ROLE_PERMS[role]
            r = client.request(
                method,
                url,
                headers={"Authorization": f"Bearer {raw}"},
                json={} if method in ("POST", "PUT", "PATCH") else None,
            )
            body = (
                r.json()
                if r.headers.get("content-type", "").startswith(
                    ("application/json", "application/problem+json")
                )
                else {}
            )
            denied = r.status_code == 403 and body.get("code") == "forbidden"
            assert denied != allowed, (
                f"{role.value} {method} {path}: status {r.status_code} {body} "
                f"(needs {sorted(p.value for p in perms)})"
            )
            checked += 1
    assert checked > 180
