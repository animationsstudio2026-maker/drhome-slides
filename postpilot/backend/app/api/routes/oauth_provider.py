"""OAuth 2.1 for MCP clients: discovery, registration, token, revoke, and the consent API."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.deps import WorkspaceContext, client_ip, get_limiter, require
from app.core.ratelimit import RateLimiter
from app.db.session import get_db
from app.permissions import Perm
from app.services import oauth_provider as op

public = APIRouter(tags=["oauth2"], include_in_schema=False)
api = APIRouter(tags=["oauth2"])
NO_STORE = {"Cache-Control": "no-store", "Pragma": "no-cache"}


def _limited(limiter: RateLimiter, request: Request, kind: str, limit: int, window_s: int) -> bool:
    return not limiter.hit(
        f"oauth2:{kind}:{client_ip(request) or 'unknown'}", limit, window_s
    ).allowed


TOO_MANY = op.OAuthError("slow_down", "Too many requests; try again later", 429)


def _err(e: op.OAuthError) -> JSONResponse:
    return JSONResponse(
        {"error": e.error, "error_description": e.description},
        status_code=e.status,
        headers=NO_STORE,
    )


@public.get("/.well-known/oauth-authorization-server")
def as_metadata() -> dict[str, Any]:
    return op.metadata()


@public.get("/.well-known/oauth-protected-resource")
@public.get("/.well-known/oauth-protected-resource/mcp")
def resource_metadata() -> dict[str, Any]:
    return op.resource_metadata()


@public.post("/oauth2/register", status_code=201)
async def register(
    request: Request,
    db: Session = Depends(get_db),
    limiter: RateLimiter = Depends(get_limiter),
) -> JSONResponse:
    if _limited(limiter, request, "register", 20, 3600):
        return _err(TOO_MANY)
    try:
        body = await request.json()
    except ValueError:
        return _err(op.OAuthError("invalid_client_metadata", "Send JSON"))
    if not isinstance(body, dict):
        return _err(op.OAuthError("invalid_client_metadata", "Send a JSON object"))
    try:
        return JSONResponse(op.register(db, body), status_code=201, headers=NO_STORE)
    except op.OAuthError as e:
        return _err(e)


@public.post("/oauth2/token")
async def token(
    request: Request,
    db: Session = Depends(get_db),
    limiter: RateLimiter = Depends(get_limiter),
) -> JSONResponse:
    if _limited(limiter, request, "token", 60, 60):
        return _err(TOO_MANY)
    form = {k: str(v) for k, v in (await request.form()).items()}
    try:
        return JSONResponse(op.token(db, form), headers=NO_STORE)
    except op.OAuthError as e:
        db.rollback()
        return _err(e)


@public.post("/oauth2/revoke")
async def revoke(request: Request, db: Session = Depends(get_db)) -> JSONResponse:
    form = {k: str(v) for k, v in (await request.form()).items()}
    op.revoke(db, form)
    return JSONResponse({}, headers=NO_STORE)


class AuthorizeIn(BaseModel):
    client_id: str = Field(..., max_length=64)
    redirect_uri: str = Field(..., max_length=1000)
    code_challenge: str = Field("", max_length=128)
    code_challenge_method: str = "S256"
    state: str | None = Field(None, max_length=1000)
    approve: bool


@api.get("/oauth2/consent")
def consent(
    client_id: str,
    redirect_uri: str,
    ctx: WorkspaceContext = Depends(require(Perm.TOKENS_MANAGE)),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return {
        **op.describe(db, client_id, redirect_uri),
        "workspace": ctx.workspace.name,
        "user": ctx.user.email,
    }


@api.post("/oauth2/authorize")
def authorize(
    body: AuthorizeIn,
    ctx: WorkspaceContext = Depends(require(Perm.TOKENS_MANAGE)),
    db: Session = Depends(get_db),
) -> dict[str, str]:
    url = op.authorize(
        db,
        ctx.user,
        ctx.workspace,
        client_id=body.client_id,
        redirect_uri=body.redirect_uri,
        code_challenge=body.code_challenge,
        code_challenge_method=body.code_challenge_method,
        state=body.state,
        approve=body.approve,
        actor=ctx.actor,
    )
    return {"redirect_to": url}
