"""Connected social accounts: OAuth connect/callback, demo accounts, token vault with refresh."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.errors import Problem
from app.core.logging import get_logger
from app.core.security import new_token, sha256_hex
from app.core.timeutil import utcnow
from app.db.models import (
    AccountMode,
    AccountStatus,
    ActorType,
    OAuthState,
    Publication,
    PubState,
    SocialAccount,
    Workspace,
)
from app.platforms import registry
from app.platforms.base import (
    AccountInfo,
    AuthError,
    Platform,
    PlatformAdapter,
    PlatformError,
    TokenSet,
)
from app.services import audit

log = get_logger(__name__)

OAUTH_STATE_TTL = timedelta(minutes=15)
REFRESH_MARGIN = timedelta(minutes=5)

PLATFORM_SCOPES: dict[str, dict[str, list[str]]] = {
    "youtube": {
        "base": [
            "https://www.googleapis.com/auth/youtube.upload",
            "https://www.googleapis.com/auth/youtube.readonly",
        ],
        "first_comment": ["https://www.googleapis.com/auth/youtube.force-ssl"],
    },
    "instagram": {
        "base": ["instagram_business_basic", "instagram_business_content_publish"],
        "first_comment": ["instagram_business_manage_comments"],
        "analytics": ["instagram_business_manage_insights"],
    },
    "tiktok": {
        "base": ["user.info.basic", "user.info.profile", "video.publish", "video.upload"],
        "analytics": ["video.list", "user.info.stats"],
    },
}


def real_adapter(platform: str) -> PlatformAdapter:
    """The live adapter for OAuth and token work (never the mock)."""
    registry.load_builtin()
    adapter = registry.get_adapter(platform, dry_run=False)
    if adapter.__class__.__name__ == "MockAdapter":
        raise Problem(
            501,
            "platform_not_available",
            f"{platform} publishing is not available yet",
            hint="Use a demo account in dry-run mode for now.",
        )
    return adapter


def redirect_uri(platform: str) -> str:
    return f"{get_settings().oauth_redirect_base}/{platform}/callback"


# --- connect ------------------------------------------------------------------------------------
@dataclass
class ConnectStart:
    authorization_url: str | None = None
    account: SocialAccount | None = None


def start_connect(
    db: Session,
    ws: Workspace,
    user_id: uuid.UUID,
    platform: str,
    actor: audit.Actor,
    *,
    features: list[str] | None = None,
    reconnect_account_id: uuid.UUID | None = None,
    demo: bool | None = None,
) -> ConnectStart:
    """Begin connecting an account.

    Without platform credentials in .env (or with demo=True) this creates a demo account that only
    works in dry-run, so everything can be tried before any app review.
    """
    p = Platform(platform).value
    s = get_settings()
    if demo or (demo is None and not s.platform_configured(p)):
        if s.postpilot_mode == "live" and demo is None:
            raise Problem(
                400,
                "platform_not_configured",
                f"{p} credentials are not set",
                hint=f"Add the {p} app credentials to .env (see SETUP.md), or pass demo=true.",
            )
        return ConnectStart(account=create_demo_account(db, ws, p, actor))

    from app.platforms.http import new_pkce  # local import keeps module load light

    scopes = list(PLATFORM_SCOPES.get(p, {}).get("base", []))
    for f in features or []:
        scopes += PLATFORM_SCOPES.get(p, {}).get(f, [])
    state = new_token(24)
    verifier, challenge = new_pkce()
    db.add(
        OAuthState(
            state_hash=sha256_hex(state),
            workspace_id=ws.id,
            user_id=user_id,
            platform=p,
            code_verifier=verifier,
            scopes=scopes,
            reconnect_account_id=reconnect_account_id,
            expires_at=utcnow() + OAUTH_STATE_TTL,
        )
    )
    db.commit()
    adapter = real_adapter(p)
    url = adapter.authorization_url(state, challenge, redirect_uri(p), scopes)
    return ConnectStart(authorization_url=url)


def create_demo_account(
    db: Session, ws: Workspace, platform: str, actor: audit.Actor
) -> SocialAccount:
    n = (
        db.scalar(
            select(SocialAccount.id)
            .where(SocialAccount.workspace_id == ws.id, SocialAccount.platform == platform)
            .limit(1)
        )
        is not None
    )
    suffix = uuid.uuid4().hex[:6] if n else "1"
    acct = SocialAccount(
        workspace_id=ws.id,
        platform=platform,
        external_id=f"demo-{platform}-{suffix}",
        handle=f"demo_{platform}_{suffix}",
        display_name=f"Demo {platform.title()}",
        mode=AccountMode.DRY_RUN,
        is_demo=True,
        status=AccountStatus.ACTIVE,
        scopes=[],
        quota_scope_key=f"demo:{platform}",
        daily_minimum=_guardrail(ws, "daily_minimum", platform, 3),
        warn_above=_guardrail(ws, "warn_above", platform, 5),
    )
    db.add(acct)
    db.flush()
    audit.record(
        db,
        actor,
        "account.connected",
        workspace_id=ws.id,
        entity_type="social_account",
        entity_id=str(acct.id),
        after={"platform": platform, "handle": acct.handle, "demo": True},
    )
    _join_default_queue(db, ws, acct)
    db.commit()
    return acct


def _join_default_queue(db: Session, ws: Workspace, acct: SocialAccount) -> None:
    from app.services import scheduling

    scheduling.attach_account(db, ws, acct)


def _guardrail(ws: Workspace, key: str, platform: str, default: int) -> int:
    val = (ws.guardrails or {}).get(key, {})
    if isinstance(val, dict):
        return int(val.get(platform, default))
    return int(val or default)


def finish_connect(
    db: Session, platform: str, code: str, state: str, actor_ip: str | None = None
) -> SocialAccount:
    p = Platform(platform).value
    row = db.scalar(select(OAuthState).where(OAuthState.state_hash == sha256_hex(state)))
    now = utcnow()
    if not row or row.platform != p:
        raise Problem(400, "oauth_state_invalid", "Unknown or mismatched OAuth state")
    if row.used_at or row.expires_at < now:
        raise Problem(400, "oauth_state_expired", "This sign-in link expired; start again")
    row.used_at = now
    db.commit()

    adapter = real_adapter(p)
    tokens = adapter.exchange_code(code, row.code_verifier, redirect_uri(p))
    info = adapter.account_info(tokens)
    ws = db.get(Workspace, row.workspace_id)
    assert ws is not None
    actor = audit.Actor(type=ActorType.USER, id=str(row.user_id), ip=actor_ip)
    return upsert_connected(db, ws, p, tokens, info, actor, connected_by=row.user_id)


def upsert_connected(
    db: Session,
    ws: Workspace,
    platform: str,
    tokens: TokenSet,
    info: AccountInfo,
    actor: audit.Actor,
    connected_by: uuid.UUID | None = None,
) -> SocialAccount:
    acct = db.scalar(
        select(SocialAccount).where(
            SocialAccount.workspace_id == ws.id,
            SocialAccount.platform == platform,
            SocialAccount.external_id == info.external_id,
        )
    )
    created = acct is None
    if acct is None:
        acct = SocialAccount(
            workspace_id=ws.id,
            platform=platform,
            external_id=info.external_id,
            mode=AccountMode.DRY_RUN,  # switching to live is always a deliberate step
            daily_minimum=_guardrail(ws, "daily_minimum", platform, 3),
            warn_above=_guardrail(ws, "warn_above", platform, 5),
        )
        db.add(acct)
    acct.handle = info.handle
    acct.display_name = info.display_name
    acct.avatar_url = info.avatar_url
    acct.platform_meta = {**(acct.platform_meta or {}), **info.meta}
    acct.is_demo = False
    _store_tokens(acct, tokens)
    acct.quota_scope_key = _quota_scope(platform, info)
    acct.connected_by = connected_by or acct.connected_by
    was_paused = acct.status == AccountStatus.NEEDS_REAUTH
    acct.status = AccountStatus.ACTIVE
    acct.status_reason = None
    db.flush()
    if was_paused:
        resume_after_reauth(db, acct)
    audit.record(
        db,
        actor,
        "account.connected" if created else "account.reconnected",
        workspace_id=ws.id,
        entity_type="social_account",
        entity_id=str(acct.id),
        after={"platform": platform, "handle": acct.handle, "scopes": acct.scopes},
    )
    if created:
        _join_default_queue(db, ws, acct)
    db.commit()
    return acct


def _quota_scope(platform: str, info: AccountInfo) -> str:
    s = get_settings()
    if platform == "youtube":  # quota belongs to the Google Cloud project, shared by all channels
        return f"youtube:project:{(s.google_client_id or 'none').split('-')[0]}"
    return f"{platform}:account:{info.external_id}"


def _store_tokens(acct: SocialAccount, tokens: TokenSet) -> None:
    acct.access_token = tokens.access_token
    if tokens.refresh_token:
        acct.refresh_token = tokens.refresh_token
    acct.access_expires_at = tokens.access_expires_at
    acct.refresh_expires_at = tokens.refresh_expires_at
    if tokens.scopes:
        acct.scopes = tokens.scopes
    acct.last_refreshed_at = utcnow()


# --- token vault ----------------------------------------------------------------------------------
def token_set(acct: SocialAccount) -> TokenSet:
    return TokenSet(
        access_token=acct.access_token or "",
        refresh_token=acct.refresh_token,
        access_expires_at=acct.access_expires_at,
        refresh_expires_at=acct.refresh_expires_at,
        scopes=list(acct.scopes or []),
    )


def _margin(adapter: PlatformAdapter) -> timedelta:
    m = getattr(adapter, "refresh_margin", None)
    return m if isinstance(m, timedelta) else REFRESH_MARGIN


def tokens_for(db: Session, acct: SocialAccount, adapter: PlatformAdapter) -> TokenSet:
    """Current tokens, refreshed first if they expire within the adapter's refresh margin
    (5 minutes by default; days for Instagram's 60-day self-refreshing tokens).

    AuthError from the refresh marks the account `needs_reauth` and is re-raised.
    """
    if acct.is_demo:
        return TokenSet(access_token="demo")  # noqa: S106 - placeholder for dry-run accounts
    tokens = token_set(acct)
    exp = acct.access_expires_at
    margin = _margin(adapter)
    if exp is None or exp - margin > utcnow():
        return tokens
    if not db.bind or db.bind.dialect.name == "postgresql":  # serialize refreshes per account
        db.execute(select(SocialAccount.id).where(SocialAccount.id == acct.id).with_for_update())
        db.refresh(acct)
        if acct.access_expires_at and acct.access_expires_at - margin > utcnow():
            db.commit()
            return token_set(acct)
    try:
        new = adapter.refresh(tokens)
    except AuthError as exc:
        mark_needs_reauth(db, acct, str(exc))
        raise
    _store_tokens(acct, new)
    db.commit()
    log.info("account.token_refreshed", account_id=str(acct.id), platform=acct.platform)
    return token_set(acct)


def refresh_due(db: Session) -> dict[str, int]:
    """Refresh tokens that expire within their adapter's margin, even with nothing to post.

    Instagram's long-lived token dies after 60 days unless refreshed; an account that posts
    rarely would otherwise lose it. Live, non-demo accounts only (dry-run never calls a platform).
    """
    registry.load_builtin()
    out = {"checked": 0, "refreshed": 0, "failed": 0}
    rows = db.scalars(
        select(SocialAccount).where(
            SocialAccount.is_demo.is_(False),
            SocialAccount.status == AccountStatus.ACTIVE,
        )
    ).all()
    for acct in rows:
        if not acct.access_token or not registry.is_registered(acct.platform):
            continue
        adapter = registry.get_adapter(acct.platform, dry_run=False)
        exp = acct.access_expires_at
        out["checked"] += 1
        now = utcnow()
        # Short-lived access tokens (Google 1 h, TikTok 24 h) refresh on demand before a post;
        # here we only renew what would otherwise die: long-lived tokens near their end
        # (Instagram) and refresh tokens near theirs (TikTok's rotate on every refresh).
        own_margin = getattr(adapter, "refresh_margin", None)
        access_due = own_margin is not None and exp is not None and exp - own_margin <= now
        rexp = acct.refresh_expires_at
        refresh_due_soon = rexp is not None and rexp - timedelta(days=30) <= now
        if not (access_due or refresh_due_soon):
            continue
        try:
            tokens_for(db, acct, adapter)
            out["refreshed"] += 1
        except Exception as exc:  # one account's failure mustn't stop the rest
            db.rollback()
            out["failed"] += 1
            log.warning("account.refresh_failed", account_id=str(acct.id), error=str(exc)[:200])
    return out


def mark_needs_reauth(db: Session, acct: SocialAccount, reason: str) -> None:
    acct.status = AccountStatus.NEEDS_REAUTH
    acct.status_reason = reason[:500]
    audit.record(
        db,
        audit.Actor.system(),
        "account.needs_reauth",
        workspace_id=acct.workspace_id,
        entity_type="social_account",
        entity_id=str(acct.id),
        after={"reason": reason[:300]},
    )
    ws = db.get(Workspace, acct.workspace_id)
    if ws is not None:
        from app.services import alerts

        alerts.alert(
            db,
            ws,
            "account_needs_reauth",
            f"Reconnect {acct.platform} @{acct.handle}",
            f"{acct.platform} rejected PostPilot's access to @{acct.handle} ({reason[:200]}).\n"
            "Its posts are paused and resume by themselves after you reconnect it in Accounts.",
            dedupe=str(acct.id),
        )
    db.commit()
    log.warning("account.needs_reauth", account_id=str(acct.id), reason=reason)


def resume_after_reauth(db: Session, acct: SocialAccount) -> int:
    """Publications paused because the account lost auth go back to the schedule."""
    res = db.execute(
        update(Publication)
        .where(
            Publication.social_account_id == acct.id,
            Publication.state == PubState.PAUSED,
            Publication.state_reason == "account_needs_reauth",
        )
        .values(state=PubState.SCHEDULED, state_reason=None, next_attempt_at=utcnow())
    )
    return int(getattr(res, "rowcount", 0) or 0)


# --- management -----------------------------------------------------------------------------------
def list_accounts(db: Session, ws_id: uuid.UUID) -> list[SocialAccount]:
    return list(
        db.scalars(
            select(SocialAccount)
            .where(SocialAccount.workspace_id == ws_id, SocialAccount.status != "disabled")
            .order_by(SocialAccount.platform, SocialAccount.handle)
        )
    )


def get_account(db: Session, ws_id: uuid.UUID, account_id: uuid.UUID | str) -> SocialAccount:
    try:
        aid = account_id if isinstance(account_id, uuid.UUID) else uuid.UUID(str(account_id))
    except ValueError:
        raise Problem(404, "not_found", "Account not found") from None
    acct = db.get(SocialAccount, aid)
    if not acct or acct.workspace_id != ws_id:
        raise Problem(404, "not_found", "Account not found")
    return acct


def update_account(
    db: Session, acct: SocialAccount, changes: dict[str, Any], actor: audit.Actor
) -> SocialAccount:
    before = {k: getattr(acct, k) for k in changes if k not in ("paused", "tiktok_settings")}
    if "mode" in changes:
        mode = AccountMode(changes["mode"])
        if mode == AccountMode.LIVE and acct.is_demo:
            raise Problem(
                400,
                "demo_account_cannot_go_live",
                "Demo accounts only work in dry-run",
                hint="Connect the real account with OAuth, then switch it to live.",
            )
        if mode == AccountMode.INBOX and acct.platform != "tiktok":
            raise Problem(400, "inbox_mode_tiktok_only", "Inbox mode exists only for TikTok")
    if "tiktok_settings" in changes:
        if acct.platform != "tiktok":
            raise Problem(400, "tiktok_only", "TikTok settings apply to TikTok accounts only")
        st = dict(changes.pop("tiktok_settings"))
        if not st.get("music_consent"):
            raise Problem(
                400,
                "music_consent_required",
                "Agree to TikTok's Music Usage Confirmation to post",
                hint="https://www.tiktok.com/legal/page/global/music-usage-confirmation/en",
            )
        if st.get("brand_content") and st.get("privacy_level") == "SELF_ONLY":
            raise Problem(400, "tiktok_branded_private", "Branded content can't be private")
        st["set_at"] = utcnow().isoformat()
        before["post_settings"] = (acct.platform_meta or {}).get("post_settings")
        changes["platform_meta"] = {**(acct.platform_meta or {}), "post_settings": st}
    if "paused" in changes:
        paused = bool(changes.pop("paused"))
        before["status"] = acct.status
        if paused:
            acct.status = AccountStatus.PAUSED
        elif acct.status == AccountStatus.PAUSED:
            acct.status = AccountStatus.ACTIVE
        changes["status"] = acct.status
    for k, v in changes.items():
        setattr(acct, k, v)
    audit.record(
        db,
        actor,
        "account.updated",
        workspace_id=acct.workspace_id,
        entity_type="social_account",
        entity_id=str(acct.id),
        before={k: str(v) for k, v in before.items()},
        after={k: str(v) for k, v in changes.items()},
    )
    db.commit()
    return acct


DEMO_CREATOR = {
    "creator_username": "demo",
    "creator_nickname": "Demo creator",
    "creator_avatar_url": None,
    "privacy_level_options": [
        "PUBLIC_TO_EVERYONE",
        "MUTUAL_FOLLOW_FRIENDS",
        "FOLLOWER_OF_CREATOR",
        "SELF_ONLY",
    ],
    "comment_disabled": False,
    "duet_disabled": False,
    "stitch_disabled": False,
    "max_video_post_duration_sec": 600,
}


def creator_info(db: Session, acct: SocialAccount) -> dict[str, Any]:
    """Live TikTok creator info for the posting-settings UI (a sample for demo accounts)."""
    if acct.platform != "tiktok":
        raise Problem(400, "tiktok_only", "Creator info exists only for TikTok accounts")
    if acct.is_demo or not acct.access_token:
        return {**DEMO_CREATOR, "creator_username": acct.handle, "demo": True}
    adapter = real_adapter("tiktok")
    try:
        info: dict[str, Any] = adapter.creator_info(  # type: ignore[attr-defined]
            tokens_for(db, acct, adapter)
        )
    except PlatformError as exc:
        raise Problem(502, exc.code or "tiktok_error", str(exc)) from None
    return info


def disconnect(db: Session, acct: SocialAccount, actor: audit.Actor) -> None:
    if not acct.is_demo and acct.access_token:
        adapter = real_adapter(acct.platform)
        revoke = getattr(adapter, "revoke", None)
        if revoke:
            revoke(token_set(acct))
    has_history = db.scalar(
        select(Publication.id).where(Publication.social_account_id == acct.id).limit(1)
    )
    audit.record(
        db,
        actor,
        "account.disconnected",
        workspace_id=acct.workspace_id,
        entity_type="social_account",
        entity_id=str(acct.id),
        before={"platform": acct.platform, "handle": acct.handle},
    )
    if has_history:  # keep history; drop the credentials
        db.execute(
            update(Publication)
            .where(
                Publication.social_account_id == acct.id,
                Publication.state.in_(
                    [PubState.SCHEDULED, PubState.RETRY_WAIT, PubState.DEFERRED, PubState.PAUSED]
                ),
            )
            .values(state=PubState.CANCELED, state_reason="account_disconnected")
        )
        acct.status = AccountStatus.DISABLED
        acct.access_token = None
        acct.refresh_token = None
    else:
        db.delete(acct)
    db.commit()


def is_dry_run(acct: SocialAccount) -> bool:
    """Dry-run unless BOTH the install (POSTPILOT_MODE) and the account are live."""
    return (
        get_settings().postpilot_mode != "live" or acct.mode == AccountMode.DRY_RUN or acct.is_demo
    )
