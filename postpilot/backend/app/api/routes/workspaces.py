from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import AuthContext, WorkspaceContext, get_full_auth, require
from app.api.schemas import (
    KillSwitchIn,
    MemberIn,
    MemberOut,
    MemberPatch,
    WorkspaceIn,
    WorkspaceOut,
    WorkspacePatch,
)
from app.core import security
from app.core.errors import Problem, not_found
from app.db.models import Membership, Role, User, Workspace
from app.db.session import get_db
from app.notify.email import send_email
from app.permissions import Perm
from app.services import audit
from app.services import auth as auth_svc
from app.services.workspaces import (
    create_workspace,
    get_membership,
    owner_count,
    validate_timezone,
)

router = APIRouter(prefix="/workspaces", tags=["workspaces"])


def _out(ws: Workspace, role: str | None) -> WorkspaceOut:
    out = WorkspaceOut.model_validate(ws)
    out.role = role
    return out


def _ctx_for(ws_id: uuid.UUID, ctx: WorkspaceContext) -> None:
    if ctx.workspace.id != ws_id:
        raise Problem(403, "wrong_workspace", "send X-Workspace-Id for the workspace you change")


@router.get("", response_model=list[WorkspaceOut])
def list_workspaces(
    auth: AuthContext = Depends(get_full_auth), db: Session = Depends(get_db)
) -> list[WorkspaceOut]:
    rows = db.execute(
        select(Workspace, Membership.role)
        .join(Membership)
        .where(Membership.user_id == auth.user.id)
        .order_by(Membership.created_at)
    ).all()
    if auth.token is not None:
        rows = [r for r in rows if r[0].id == auth.token.workspace_id]
    return [_out(ws, role) for ws, role in rows]


@router.post("", response_model=WorkspaceOut, status_code=201)
def create(
    body: WorkspaceIn,
    request: Request,
    auth: AuthContext = Depends(get_full_auth),
    db: Session = Depends(get_db),
) -> WorkspaceOut:
    if auth.token is not None:
        raise Problem(403, "session_required", "create workspaces from a signed-in session")
    ws = create_workspace(db, auth.user, body.name, body.timezone)
    audit.record(
        db,
        auth.actor(request),
        "workspace.created",
        workspace_id=ws.id,
        entity_type="workspace",
        entity_id=ws.id,
        after={"name": ws.name},
    )
    db.commit()
    return _out(ws, Role.OWNER.value)


@router.get("/current", response_model=WorkspaceOut)
def current(ctx: WorkspaceContext = Depends(require(Perm.WORKSPACE_READ))) -> WorkspaceOut:
    return _out(ctx.workspace, ctx.role)


@router.patch("/{ws_id}", response_model=WorkspaceOut)
def update(
    ws_id: uuid.UUID,
    body: WorkspacePatch,
    ctx: WorkspaceContext = Depends(require(Perm.WORKSPACE_MANAGE)),
    db: Session = Depends(get_db),
) -> WorkspaceOut:
    _ctx_for(ws_id, ctx)
    ws = ctx.workspace
    data = body.model_dump(exclude_unset=True)
    if data.get("timezone"):
        validate_timezone(data["timezone"])
    before = {k: getattr(ws, k) for k in data}
    for k, v in data.items():
        if v is not None:
            setattr(ws, k, v)
    b, a = audit.diff(before, {k: getattr(ws, k) for k in data})
    audit.record(
        db,
        ctx.actor,
        "workspace.updated",
        workspace_id=ws.id,
        entity_type="workspace",
        entity_id=ws.id,
        before=b,
        after=a,
    )
    db.commit()
    return _out(ws, ctx.role)


@router.post("/{ws_id}/kill-switch", response_model=WorkspaceOut)
def kill_switch(
    ws_id: uuid.UUID,
    body: KillSwitchIn,
    ctx: WorkspaceContext = Depends(require(Perm.KILL_SWITCH)),
    db: Session = Depends(get_db),
) -> WorkspaceOut:
    _ctx_for(ws_id, ctx)
    before = ctx.workspace.kill_switch
    ctx.workspace.kill_switch = body.enabled
    audit.record(
        db,
        ctx.actor,
        "workspace.kill_switch",
        workspace_id=ws_id,
        entity_type="workspace",
        entity_id=ws_id,
        before={"enabled": before},
        after={"enabled": body.enabled, "reason": body.reason},
    )
    db.commit()
    return _out(ctx.workspace, ctx.role)


# --- members ---------------------------------------------------------------------------------
@router.get("/{ws_id}/members", response_model=list[MemberOut])
def list_members(
    ws_id: uuid.UUID,
    ctx: WorkspaceContext = Depends(require(Perm.WORKSPACE_READ)),
    db: Session = Depends(get_db),
) -> list[MemberOut]:
    _ctx_for(ws_id, ctx)
    rows = db.execute(
        select(Membership, User)
        .join(User)
        .where(Membership.workspace_id == ws_id)
        .order_by(Membership.created_at)
    ).all()
    return [
        MemberOut(
            user_id=u.id,
            email=u.email,
            display_name=u.display_name,
            role=m.role,
            totp_enabled=u.totp_enabled,
        )
        for m, u in rows
    ]


@router.post("/{ws_id}/members", response_model=MemberOut, status_code=201)
def add_member(
    ws_id: uuid.UUID,
    body: MemberIn,
    request: Request,
    ctx: WorkspaceContext = Depends(require(Perm.MEMBERS_MANAGE)),
    db: Session = Depends(get_db),
) -> MemberOut:
    _ctx_for(ws_id, ctx)
    email = auth_svc.normalize_email(body.email)
    user = db.scalar(select(User).where(User.email == email))
    invited = False
    if user is None:
        user = auth_svc.create_user(db, email, security.new_token(24))
        invited = True
    if get_membership(db, user.id, ws_id):
        raise Problem(409, "already_member", f"{email} is already a member")
    db.add(Membership(user_id=user.id, workspace_id=ws_id, role=body.role))
    audit.record(
        db,
        ctx.actor,
        "member.added",
        workspace_id=ws_id,
        entity_type="user",
        entity_id=user.id,
        after={"email": email, "role": body.role},
    )
    db.commit()
    if invited:
        auth_svc.request_password_reset(db, email)
    else:
        send_email(
            email,
            f"You were added to {ctx.workspace.name} on PostPilot",
            f"Your role: {body.role}.",
        )
    return MemberOut(
        user_id=user.id,
        email=user.email,
        display_name=user.display_name,
        role=body.role,
        totp_enabled=user.totp_enabled,
    )


@router.patch("/{ws_id}/members/{user_id}", response_model=MemberOut)
def change_role(
    ws_id: uuid.UUID,
    user_id: uuid.UUID,
    body: MemberPatch,
    ctx: WorkspaceContext = Depends(require(Perm.MEMBERS_MANAGE)),
    db: Session = Depends(get_db),
) -> MemberOut:
    _ctx_for(ws_id, ctx)
    m = get_membership(db, user_id, ws_id)
    if m is None:
        raise not_found("member")
    if m.role == Role.OWNER.value and body.role != Role.OWNER.value and owner_count(db, ws_id) <= 1:
        raise Problem(409, "last_owner", "a workspace needs at least one owner")
    before = m.role
    m.role = body.role
    audit.record(
        db,
        ctx.actor,
        "member.role_changed",
        workspace_id=ws_id,
        entity_type="user",
        entity_id=user_id,
        before={"role": before},
        after={"role": body.role},
    )
    db.commit()
    u = m.user
    return MemberOut(
        user_id=u.id,
        email=u.email,
        display_name=u.display_name,
        role=m.role,
        totp_enabled=u.totp_enabled,
    )


@router.delete("/{ws_id}/members/{user_id}", status_code=204)
def remove_member(
    ws_id: uuid.UUID,
    user_id: uuid.UUID,
    ctx: WorkspaceContext = Depends(require(Perm.MEMBERS_MANAGE)),
    db: Session = Depends(get_db),
) -> Response:
    _ctx_for(ws_id, ctx)
    m = get_membership(db, user_id, ws_id)
    if m is None:
        raise not_found("member")
    if m.role == Role.OWNER.value and owner_count(db, ws_id) <= 1:
        raise Problem(409, "last_owner", "a workspace needs at least one owner")
    db.delete(m)
    audit.record(
        db,
        ctx.actor,
        "member.removed",
        workspace_id=ws_id,
        entity_type="user",
        entity_id=user_id,
        before={"role": m.role},
    )
    db.commit()
    return Response(status_code=204)


@router.get("/{ws_id}/settings-export")
def settings_export(
    ws_id: uuid.UUID,
    ctx: WorkspaceContext = Depends(require(Perm.SETTINGS_MANAGE)),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """The workspace's setup as JSON (no posts, media, tokens or webhook URLs)."""
    from app.services import settings_io

    _same(ctx, ws_id)
    return settings_io.export(db, ctx.workspace)


@router.post("/{ws_id}/settings-import")
def settings_import(
    ws_id: uuid.UUID,
    body: dict[str, Any],
    ctx: WorkspaceContext = Depends(require(Perm.SETTINGS_MANAGE)),
    db: Session = Depends(get_db),
) -> dict[str, int]:
    """Merge an export into this workspace (by name; nothing is deleted)."""
    from app.services import settings_io

    _same(ctx, ws_id)
    return settings_io.import_(db, ctx.workspace, body, ctx.actor)


def _same(ctx: WorkspaceContext, ws_id: uuid.UUID) -> None:
    if ctx.workspace.id != ws_id:
        raise Problem(403, "wrong_workspace", "Open that workspace first (X-Workspace-Id)")
