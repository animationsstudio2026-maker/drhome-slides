"""OAuth 2.1 authorization server for MCP clients (claude.ai custom connectors).

- Discovery: RFC 8414 (/.well-known/oauth-authorization-server) and RFC 9728
  (/.well-known/oauth-protected-resource) pointing at /mcp.
- Dynamic client registration (RFC 7591): public clients only (no secret), PKCE S256 required.
- Authorization: the signed-in user approves on the web UI's /authorize page, for the workspace
  they have open; the code lives 10 minutes and works once.
- Tokens: the access token is a normal PostPilot agent token (1 hour) with the user's role, so
  every permission check and the audit log treat it like any agent; the refresh token (30 days)
  rotates on every use, and reuse of an old one revokes the whole grant.
"""

from __future__ import annotations

import base64
import hashlib
import urllib.parse
import uuid
from datetime import timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import security
from app.core.config import get_settings
from app.core.errors import Problem
from app.core.timeutil import ensure_utc, utcnow
from app.db.models import ApiToken, OAuthClient, OAuthGrant, TokenKind, User, Workspace
from app.services import audit, tokens

CODE_TTL = timedelta(minutes=10)
ACCESS_TTL = timedelta(hours=1)
REFRESH_TTL = timedelta(days=30)
SCOPE = "postpilot"


class OAuthError(Exception):
    """RFC 6749 error response ({"error": code, "error_description": ...}, HTTP 400/401)."""

    def __init__(self, error: str, description: str, status: int = 400) -> None:
        super().__init__(description)
        self.error, self.description, self.status = error, description, status


def issuer() -> str:
    return get_settings().public_base_url.rstrip("/")


def metadata() -> dict[str, Any]:
    base = issuer()
    web = get_settings().web_base_url.rstrip("/")
    return {
        "issuer": base,
        "authorization_endpoint": f"{web}/authorize",
        "token_endpoint": f"{base}/oauth2/token",
        "registration_endpoint": f"{base}/oauth2/register",
        "revocation_endpoint": f"{base}/oauth2/revoke",
        "response_types_supported": ["code"],
        "grant_types_supported": ["authorization_code", "refresh_token"],
        "code_challenge_methods_supported": ["S256"],
        "token_endpoint_auth_methods_supported": ["none"],
        "scopes_supported": [SCOPE],
    }


def resource_metadata() -> dict[str, Any]:
    base = issuer()
    return {
        "resource": f"{base}/mcp",
        "authorization_servers": [base],
        "scopes_supported": [SCOPE],
        "bearer_methods_supported": ["header"],
        "resource_name": "PostPilot",
    }


def _redirect_ok(uri: str) -> bool:
    u = urllib.parse.urlsplit(uri)
    if u.fragment or not u.hostname:
        return False
    if u.scheme == "https":
        return True
    return u.scheme == "http" and u.hostname in ("localhost", "127.0.0.1", "::1")


def register(db: Session, body: dict[str, Any]) -> dict[str, Any]:
    uris = body.get("redirect_uris") or []
    if not isinstance(uris, list) or not uris or len(uris) > 10:
        raise OAuthError("invalid_redirect_uri", "Give 1-10 redirect_uris")
    for u in uris:
        if not isinstance(u, str) or len(u) > 1000 or not _redirect_ok(u):
            raise OAuthError("invalid_redirect_uri", f"Not allowed: {u!r} (https only)")
    method = body.get("token_endpoint_auth_method", "none")
    if method != "none":
        raise OAuthError("invalid_client_metadata", "Only public clients (auth method 'none')")
    name = str(body.get("client_name") or "MCP client")[:200]
    c = OAuthClient(
        client_id=f"ppc_{security.new_token(18)}",
        name=name,
        redirect_uris=uris,
        meta={k: body[k] for k in ("client_uri", "logo_uri") if k in body},
    )
    db.add(c)
    db.commit()
    return {
        "client_id": c.client_id,
        "client_name": c.name,
        "redirect_uris": c.redirect_uris,
        "token_endpoint_auth_method": "none",
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
        "client_id_issued_at": int(c.created_at.timestamp()),
    }


def client(db: Session, client_id: str) -> OAuthClient:
    c = db.scalar(select(OAuthClient).where(OAuthClient.client_id == client_id))
    if c is None:
        raise Problem(400, "oauth_unknown_client", "Unknown client_id")
    return c


def describe(db: Session, client_id: str, redirect_uri: str) -> dict[str, Any]:
    """What the consent page shows (also validates the request before the user sees it)."""
    c = client(db, client_id)
    if redirect_uri not in c.redirect_uris:
        raise Problem(400, "oauth_bad_redirect", "redirect_uri isn't registered for this client")
    return {
        "client_name": c.name,
        "client_uri": c.meta.get("client_uri"),
        "redirect_host": urllib.parse.urlsplit(redirect_uri).hostname,
    }


def _with_query(uri: str, params: dict[str, str]) -> str:
    u = urllib.parse.urlsplit(uri)
    q = urllib.parse.parse_qsl(u.query) + [(k, v) for k, v in params.items() if v is not None]
    return urllib.parse.urlunsplit(u._replace(query=urllib.parse.urlencode(q)))


def authorize(
    db: Session,
    user: User,
    ws: Workspace,
    *,
    client_id: str,
    redirect_uri: str,
    code_challenge: str,
    code_challenge_method: str,
    state: str | None,
    approve: bool,
    actor: audit.Actor,
) -> str:
    """Returns the URL to send the browser to (code on approval, error on denial)."""
    c = client(db, client_id)
    if redirect_uri not in c.redirect_uris:
        raise Problem(400, "oauth_bad_redirect", "redirect_uri isn't registered for this client")
    if not approve:
        return _with_query(redirect_uri, {"error": "access_denied", "state": state or ""})
    if code_challenge_method != "S256" or not (43 <= len(code_challenge) <= 128):
        return _with_query(
            redirect_uri,
            {
                "error": "invalid_request",
                "error_description": "PKCE S256 required",
                "state": state or "",
            },
        )
    code = security.new_token(32)
    g = OAuthGrant(
        client_id=c.client_id,
        user_id=user.id,
        workspace_id=ws.id,
        scopes=["*"],
        redirect_uri=redirect_uri,
        code_hash=security.sha256_hex(code),
        code_challenge=code_challenge,
        code_expires_at=utcnow() + CODE_TTL,
    )
    db.add(g)
    db.flush()
    audit.record(
        db,
        actor,
        "oauth.authorized",
        workspace_id=ws.id,
        entity_type="oauth_grant",
        entity_id=str(g.id),
        after={"client": c.name, "client_id": c.client_id},
    )
    db.commit()
    params = {"code": code}
    if state:
        params["state"] = state
    params["iss"] = issuer()
    return _with_query(redirect_uri, params)


def _s256(verifier: str) -> str:
    return (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    )


def _issue(db: Session, g: OAuthGrant) -> dict[str, Any]:
    user = db.get(User, g.user_id)
    ws = db.get(Workspace, g.workspace_id)
    if user is None or ws is None or not user.is_active:
        raise OAuthError("invalid_grant", "The user or workspace no longer exists")
    if g.access_token_id:  # the previous access token dies with the rotation
        old = db.get(ApiToken, g.access_token_id)
        if old is not None and old.revoked_at is None:
            old.revoked_at = utcnow()
    c = db.scalar(select(OAuthClient).where(OAuthClient.client_id == g.client_id))
    raw, tok = tokens.create_token(
        db,
        user,
        ws,
        f"OAuth: {c.name if c else g.client_id}"[:120],
        TokenKind.AGENT,
        scopes=list(g.scopes),
        expires_at=utcnow() + ACCESS_TTL,
    )
    refresh = security.new_token(40)
    g.refresh_hash = security.sha256_hex(refresh)
    g.refresh_expires_at = utcnow() + REFRESH_TTL
    g.access_token_id = tok.id
    db.commit()
    return {
        "access_token": raw,
        "token_type": "Bearer",
        "expires_in": int(ACCESS_TTL.total_seconds()),
        "refresh_token": refresh,
        "scope": SCOPE,
    }


def token(db: Session, form: dict[str, str]) -> dict[str, Any]:
    gt = form.get("grant_type")
    cid = form.get("client_id", "")
    if not db.scalar(select(OAuthClient.id).where(OAuthClient.client_id == cid)):
        raise OAuthError("invalid_client", "Unknown client_id", 401)
    now = utcnow()
    if gt == "authorization_code":
        code = form.get("code", "")
        g = db.scalar(select(OAuthGrant).where(OAuthGrant.code_hash == security.sha256_hex(code)))
        if g is None or g.client_id != cid or g.revoked_at is not None:
            raise OAuthError("invalid_grant", "Unknown or used code")
        if g.code_expires_at is None or ensure_utc(g.code_expires_at) < now:
            raise OAuthError("invalid_grant", "Code expired")
        if form.get("redirect_uri") != g.redirect_uri:
            raise OAuthError("invalid_grant", "redirect_uri doesn't match")
        verifier = form.get("code_verifier", "")
        if not verifier or _s256(verifier) != g.code_challenge:
            raise OAuthError("invalid_grant", "PKCE verification failed")
        g.code_hash = None  # single use
        g.code_expires_at = None
        return _issue(db, g)
    if gt == "refresh_token":
        rt = form.get("refresh_token", "")
        h = security.sha256_hex(rt)
        g = db.scalar(select(OAuthGrant).where(OAuthGrant.refresh_hash == h))
        if g is None:
            _revoke_reused(db, h)
            raise OAuthError("invalid_grant", "Unknown refresh token")
        if g.client_id != cid or g.revoked_at is not None:
            raise OAuthError("invalid_grant", "Refresh token revoked")
        if g.refresh_expires_at is None or ensure_utc(g.refresh_expires_at) < now:
            raise OAuthError("invalid_grant", "Refresh token expired")
        _remember_used(db, g, h)
        return _issue(db, g)
    raise OAuthError("unsupported_grant_type", f"grant_type {gt!r} isn't supported")


# Old refresh tokens are remembered (hashed) so reuse can be detected and the grant revoked.
def _remember_used(db: Session, g: OAuthGrant, h: str) -> None:
    from app.services.system import set_state

    set_state(db, f"oauth_used:{h}", {"grant": str(g.id)})


def _revoke_reused(db: Session, h: str) -> None:
    from app.services.system import get_state

    seen = get_state(db, f"oauth_used:{h}")
    if not seen:
        return
    g = db.get(OAuthGrant, uuid.UUID(seen["grant"]))
    if g is not None and g.revoked_at is None:
        revoke_grant(db, g)


def revoke_grant(db: Session, g: OAuthGrant) -> None:
    g.revoked_at = utcnow()
    g.refresh_hash = None
    if g.access_token_id:
        t = db.get(ApiToken, g.access_token_id)
        if t is not None and t.revoked_at is None:
            t.revoked_at = utcnow()
    db.commit()


def revoke(db: Session, form: dict[str, str]) -> None:
    """RFC 7009: revoke by refresh token (or access token); always 200."""
    tok = form.get("token", "")
    h = security.sha256_hex(tok)
    g = db.scalar(select(OAuthGrant).where(OAuthGrant.refresh_hash == h))
    if g is None:
        t = tokens.token_from_raw(db, tok)
        if t is not None:
            g = db.scalar(select(OAuthGrant).where(OAuthGrant.access_token_id == t.id))
    if g is not None:
        revoke_grant(db, g)
