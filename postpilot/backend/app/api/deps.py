"""Request dependencies: who is calling, in which workspace, with which permissions."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass

from fastapi import Depends, Header, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import Problem
from app.core.ratelimit import RateLimiter
from app.db.models import ActorType, ApiToken, Membership, User, UserSession, Workspace
from app.db.session import get_db
from app.permissions import Perm, perms_for
from app.services import auth as auth_svc
from app.services.audit import Actor
from app.services.tokens import token_from_raw
from app.services.workspaces import get_membership

SESSION_COOKIE = "pp_session"
CSRF_COOKIE = "pp_csrf"
CSRF_HEADER = "x-csrf-token"
UNSAFE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


def client_ip(request: Request) -> str | None:
    return request.client.host if request.client else None


@dataclass
class AuthContext:
    user: User
    session: UserSession | None = None
    token: ApiToken | None = None

    @property
    def actor_type(self) -> ActorType:
        if self.token is not None:
            return ActorType.AGENT if self.token.kind == "agent" else ActorType.API
        return ActorType.USER

    def actor(self, request: Request) -> Actor:
        label = self.user.email
        if self.token is not None:
            label = f"{self.actor_type.value}:{self.token.name}"
        return Actor(
            type=self.actor_type,
            id=str(self.token.id if self.token else self.user.id),
            label=label,
            ip=client_ip(request),
            user_agent=request.headers.get("user-agent"),
            request_id=getattr(request.state, "request_id", None),
        )


def get_limiter(request: Request) -> RateLimiter:
    limiter: RateLimiter = request.app.state.limiter
    return limiter


def get_auth(request: Request, db: Session = Depends(get_db)) -> AuthContext:
    authz = request.headers.get("authorization", "")
    if authz.lower().startswith("bearer "):
        tok = token_from_raw(db, authz[7:].strip())
        if tok is None:
            raise Problem(401, "invalid_token", "API token is invalid, expired or revoked")
        user = db.get(User, tok.user_id)
        if user is None or not user.is_active:
            raise Problem(401, "invalid_token", "token owner is inactive")
        db.commit()  # persist last_used_at
        return AuthContext(user=user, token=tok)

    raw = request.cookies.get(SESSION_COOKIE)
    if not raw:
        raise Problem(401, "not_authenticated", "sign in first")
    sess = auth_svc.session_from_token(db, raw)
    if sess is None:
        raise Problem(401, "session_expired", "your session expired; sign in again")
    if request.method in UNSAFE_METHODS:
        sent = request.headers.get(CSRF_HEADER, "")
        if not sent or sent != sess.csrf_token:
            raise Problem(
                403,
                "csrf_failed",
                "missing or wrong CSRF token",
                hint=f"send the {CSRF_COOKIE} cookie value in the X-CSRF-Token header",
            )
    user = sess.user
    if user.totp_enabled and not sess.two_factor_passed:
        raise Problem(401, "two_factor_required", "complete two-factor sign-in")
    return AuthContext(user=user, session=sess)


def get_full_auth(
    auth: AuthContext = Depends(get_auth), db: Session = Depends(get_db)
) -> AuthContext:
    if auth.session is not None and auth_svc.two_factor_setup_required(db, auth.user):
        raise Problem(
            403,
            "two_factor_setup_required",
            "workspace owners must turn on two-factor authentication",
            hint="POST /api/v1/auth/2fa/setup, then /api/v1/auth/2fa/enable",
        )
    return auth


@dataclass
class WorkspaceContext:
    auth: AuthContext
    workspace: Workspace
    role: str
    perms: frozenset[Perm]
    request: Request

    @property
    def actor(self) -> Actor:
        return self.auth.actor(self.request)

    @property
    def user(self) -> User:
        return self.auth.user


def get_workspace_ctx(
    request: Request,
    auth: AuthContext = Depends(get_full_auth),
    db: Session = Depends(get_db),
    x_workspace_id: str | None = Header(default=None),
) -> WorkspaceContext:
    ws_id: uuid.UUID | None = None
    if x_workspace_id:
        try:
            ws_id = uuid.UUID(x_workspace_id)
        except ValueError as exc:
            raise Problem(422, "invalid_workspace_id", "X-Workspace-Id is not a UUID") from exc
    if auth.token is not None:
        if ws_id is not None and ws_id != auth.token.workspace_id:
            raise Problem(403, "wrong_workspace", "this token belongs to another workspace")
        ws_id = auth.token.workspace_id
    if ws_id is None:
        ws_id = db.scalar(
            select(Membership.workspace_id)
            .where(Membership.user_id == auth.user.id)
            .order_by(Membership.created_at)
            .limit(1)
        )
        if ws_id is None:
            raise Problem(404, "no_workspace", "you are not a member of any workspace")
    membership = get_membership(db, auth.user.id, ws_id)
    if membership is None:
        raise Problem(403, "not_a_member", "you are not a member of this workspace")
    ws = db.get(Workspace, ws_id)
    assert ws is not None
    scopes = auth.token.scopes if auth.token is not None else None
    return WorkspaceContext(auth, ws, membership.role, perms_for(membership.role, scopes), request)


def require(*needed: Perm) -> Callable[..., WorkspaceContext]:
    def dep(ctx: WorkspaceContext = Depends(get_workspace_ctx)) -> WorkspaceContext:
        missing = [p.value for p in needed if p not in ctx.perms]
        if missing:
            raise Problem(403, "forbidden", f"your role ({ctx.role}) lacks: {', '.join(missing)}")
        return ctx

    dep.required_perms = needed  # type: ignore[attr-defined]  # read by the permission-matrix test
    return dep
