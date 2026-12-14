from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import WorkspaceContext, require
from app.api.schemas import TokenCreatedOut, TokenIn, TokenOut
from app.core.errors import Problem, not_found
from app.core.timeutil import utcnow
from app.db.models import ApiToken, TokenKind
from app.db.session import get_db
from app.permissions import Perm
from app.services import audit
from app.services.tokens import create_token

router = APIRouter(prefix="/api-tokens", tags=["tokens"])


@router.get("", response_model=list[TokenOut])
def list_tokens(
    ctx: WorkspaceContext = Depends(require(Perm.TOKENS_MANAGE)), db: Session = Depends(get_db)
) -> list[ApiToken]:
    return list(
        db.scalars(
            select(ApiToken)
            .where(ApiToken.workspace_id == ctx.workspace.id, ApiToken.user_id == ctx.user.id)
            .order_by(ApiToken.created_at.desc())
        )
    )


@router.post("", response_model=TokenCreatedOut, status_code=201)
def new_token(
    body: TokenIn,
    ctx: WorkspaceContext = Depends(require(Perm.TOKENS_MANAGE)),
    db: Session = Depends(get_db),
) -> TokenCreatedOut:
    if body.scopes is not None:
        unknown = [s for s in body.scopes if s != "*" and s not in Perm._value2member_map_]
        if unknown:
            raise Problem(
                422,
                "unknown_scope",
                f"unknown scopes: {', '.join(unknown)}",
                hint=f"valid: *, {', '.join(p.value for p in Perm)}",
            )
    raw, tok = create_token(
        db, ctx.user, ctx.workspace, body.name, TokenKind(body.kind), body.scopes, body.expires_at
    )
    audit.record(
        db,
        ctx.actor,
        "token.created",
        workspace_id=ctx.workspace.id,
        entity_type="api_token",
        entity_id=tok.id,
        after={"name": tok.name, "kind": tok.kind, "scopes": tok.scopes},
    )
    db.commit()
    out = TokenCreatedOut.model_validate(
        {**TokenOut.model_validate(tok).model_dump(), "token": raw}
    )
    return out


@router.delete("/{token_id}", status_code=204)
def revoke(
    token_id: uuid.UUID,
    ctx: WorkspaceContext = Depends(require(Perm.TOKENS_MANAGE)),
    db: Session = Depends(get_db),
) -> Response:
    tok = db.get(ApiToken, token_id)
    if tok is None or tok.workspace_id != ctx.workspace.id or tok.user_id != ctx.user.id:
        raise not_found("token")
    tok.revoked_at = utcnow()
    audit.record(
        db,
        ctx.actor,
        "token.revoked",
        workspace_id=ctx.workspace.id,
        entity_type="api_token",
        entity_id=tok.id,
    )
    db.commit()
    return Response(status_code=204)
