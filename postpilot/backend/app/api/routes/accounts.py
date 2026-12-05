from __future__ import annotations

import uuid
from typing import Any
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session

from app.api.content_schemas import AccountOut, AccountPatch, ConnectIn, ConnectOut
from app.api.deps import WorkspaceContext, require
from app.core.config import get_settings
from app.core.errors import Problem
from app.core.logging import get_logger
from app.db.session import get_db
from app.permissions import Perm
from app.platforms.base import PlatformError
from app.services import accounts as svc

router = APIRouter(tags=["accounts"])
log = get_logger(__name__)


@router.get("/accounts", response_model=list[AccountOut])
def list_accounts(
    ctx: WorkspaceContext = Depends(require(Perm.ACCOUNTS_READ)), db: Session = Depends(get_db)
) -> list[AccountOut]:
    return [AccountOut.of(a) for a in svc.list_accounts(db, ctx.workspace.id)]


@router.post("/accounts/connect/{platform}", response_model=ConnectOut)
def connect(
    platform: str,
    body: ConnectIn | None = None,
    ctx: WorkspaceContext = Depends(require(Perm.ACCOUNTS_MANAGE)),
    db: Session = Depends(get_db),
) -> ConnectOut:
    if platform not in ("youtube", "instagram", "tiktok"):
        raise Problem(404, "unknown_platform", f"Unknown platform '{platform}'")
    body = body or ConnectIn()
    res = svc.start_connect(
        db,
        ctx.workspace,
        ctx.user.id,
        platform,
        ctx.actor,
        features=list(body.features),
        reconnect_account_id=body.reconnect_account_id,
        demo=body.demo,
    )
    return ConnectOut(
        authorization_url=res.authorization_url,
        account=AccountOut.of(res.account) if res.account else None,
    )


@router.get("/oauth/{platform}/callback", include_in_schema=False)
def oauth_callback(
    platform: str,
    request: Request,
    code: str | None = Query(default=None),
    state: str | None = Query(default=None),
    error: str | None = Query(default=None),
    db: Session = Depends(get_db),
) -> Response:
    """The platform redirects here; we finish the exchange and send the user back to the UI."""
    web = get_settings().web_base_url.rstrip("/")
    if error or not code or not state:
        return RedirectResponse(f"{web}/accounts?{urlencode({'error': error or 'cancelled'})}")
    ip = request.client.host if request.client else None
    try:
        acct = svc.finish_connect(db, platform, code, state, ip)
    except Problem as p:
        return RedirectResponse(f"{web}/accounts?{urlencode({'error': p.code})}")
    except PlatformError as exc:
        log.warning("oauth.callback_failed", platform=platform, error=str(exc))
        return RedirectResponse(
            f"{web}/accounts?{urlencode({'error': exc.code or 'oauth_failed'})}"
        )
    return RedirectResponse(f"{web}/accounts?{urlencode({'connected': str(acct.id)})}")


@router.patch("/accounts/{account_id}", response_model=AccountOut)
def update_account(
    account_id: uuid.UUID,
    body: AccountPatch,
    ctx: WorkspaceContext = Depends(require(Perm.ACCOUNTS_MANAGE)),
    db: Session = Depends(get_db),
) -> AccountOut:
    acct = svc.get_account(db, ctx.workspace.id, account_id)
    changes = body.model_dump(exclude_unset=True, exclude_none=True)
    if "tiktok_settings" in changes:
        changes["tiktok_settings"]["set_by"] = str(ctx.user.id)
    if "timezone" in changes:
        from app.services.workspaces import validate_timezone

        validate_timezone(changes["timezone"])
    return AccountOut.of(svc.update_account(db, acct, changes, ctx.actor))


@router.get("/accounts/{account_id}/creator-info")
def creator_info(
    account_id: uuid.UUID,
    ctx: WorkspaceContext = Depends(require(Perm.ACCOUNTS_READ)),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """TikTok's live creator info (privacy options, disabled interactions, max length)."""
    return svc.creator_info(db, svc.get_account(db, ctx.workspace.id, account_id))


@router.delete("/accounts/{account_id}", status_code=204)
def disconnect(
    account_id: uuid.UUID,
    ctx: WorkspaceContext = Depends(require(Perm.ACCOUNTS_MANAGE)),
    db: Session = Depends(get_db),
) -> Response:
    svc.disconnect(db, svc.get_account(db, ctx.workspace.id, account_id), ctx.actor)
    return Response(status_code=204)
