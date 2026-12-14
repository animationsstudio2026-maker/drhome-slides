"""Bearer API tokens: `pp_<prefix>_<secret>`. Shown once; only the hash is stored."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import security
from app.core.timeutil import utcnow
from app.db.models import ApiToken, TokenKind, User, Workspace
from app.permissions import DEFAULT_AGENT_SCOPES


def create_token(
    db: Session,
    user: User,
    ws: Workspace,
    name: str,
    kind: TokenKind = TokenKind.PERSONAL,
    scopes: list[str] | None = None,
    expires_at: datetime | None = None,
) -> tuple[str, ApiToken]:
    prefix = security.new_token(6)[:8].replace("-", "x").replace("_", "y")
    raw = f"pp_{prefix}_{security.new_token(32)}"
    if scopes is None:
        scopes = list(DEFAULT_AGENT_SCOPES) if kind == TokenKind.AGENT else ["*"]
    tok = ApiToken(
        user_id=user.id,
        workspace_id=ws.id,
        name=name,
        kind=kind.value,
        token_hash=security.sha256_hex(raw),
        prefix=prefix,
        scopes=scopes,
        expires_at=expires_at,
    )
    db.add(tok)
    db.flush()
    return raw, tok


def token_from_raw(db: Session, raw: str) -> ApiToken | None:
    if not raw.startswith("pp_"):
        return None
    tok = db.scalar(select(ApiToken).where(ApiToken.token_hash == security.sha256_hex(raw)))
    now = utcnow()
    if tok is None or tok.revoked_at is not None or (tok.expires_at and tok.expires_at <= now):
        return None
    tok.last_used_at = now
    return tok
