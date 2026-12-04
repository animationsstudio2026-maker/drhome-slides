"""Agent operations: the task-shaped actions behind the MCP tools and the JSON CLI.

Everything here returns small JSON-able dicts (counts first, short ids, local times) so an AI
operator spends few tokens per call. Both MCP and the CLI call these functions, so they behave
the same way. Limits, dry-run, the kill switch and permissions all still apply.
"""

from __future__ import annotations

import uuid
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import String, cast, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.errors import Problem
from app.core.timeutil import utcnow
from app.db.models import (
    AccountStatus,
    AppState,
    Post,
    Publication,
    PubState,
    SocialAccount,
    Workspace,
)
from app.permissions import Perm
from app.services import accounts as accounts_svc
from app.services import audit, media, posts, publisher
from app.services.system import global_kill_switch

SHORT = 10  # hex chars from the random tail of a UUIDv7


@dataclass
class OpCtx:
    db: Session
    workspace: Workspace
    actor: audit.Actor
    perms: frozenset[Perm]
    user_id: uuid.UUID | None = None
    source: str = "agent"

    def need(self, *perms: Perm) -> None:
        missing = [p.value for p in perms if p not in self.perms]
        if missing:
            raise Problem(
                403,
                "forbidden",
                f"this token lacks: {', '.join(missing)}",
                hint="Create an agent token with more scopes in Settings -> API & agent tokens.",
            )

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.workspace.timezone or get_settings().default_timezone)


def sid(u: uuid.UUID | str | None) -> str | None:
    """Short id: the random tail of the UUID (unique enough per workspace)."""
    if u is None:
        return None
    return uuid.UUID(str(u)).hex[-SHORT:]


def local(ctx: OpCtx, dt: datetime | None) -> str | None:
    if dt is None:
        return None
    return dt.astimezone(ctx.tz).strftime("%a %b %d %H:%M")


def resolve(ctx: OpCtx, model: Any, ref: str, what: str) -> Any:
    """Find a row by full UUID or short id, within the workspace."""
    ref = str(ref).strip()
    try:
        full: uuid.UUID | None = uuid.UUID(ref)
    except ValueError:
        full = None
    if full is not None:
        row = ctx.db.get(model, full)
    else:
        row = None
        tail = ref.replace("-", "").lower()
        if len(tail) >= 6 and all(c in "0123456789abcdef" for c in tail):
            rows = list(
                ctx.db.scalars(
                    select(model)
                    .where(
                        model.workspace_id == ctx.workspace.id,
                        cast(model.id, String).like(f"%{tail}"),
                    )
                    .limit(2)
                )
            )
            if len(rows) > 1:
                raise Problem(409, "ambiguous_id", f"{what} id '{ref}' matches more than one")
            row = rows[0] if rows else None
    if row is None or row.workspace_id != ctx.workspace.id:
        raise Problem(404, "not_found", f"{what} '{ref}' not found")
    return row


# --- status ---------------------------------------------------------------------------------------
def _heartbeat_age(db: Session, name: str) -> int | None:
    row = db.get(AppState, f"heartbeat:{name}")
    if not row or not isinstance(row.value, dict) or "at" not in row.value:
        return None
    at = datetime.fromisoformat(row.value["at"])
    return int((utcnow() - at).total_seconds())


def status(ctx: OpCtx) -> dict[str, Any]:
    """Today per account vs its daily minimum, what needs attention, and autopilot health."""
    ctx.need(Perm.WORKSPACE_READ)
    db = ctx.db
    now = utcnow()
    day0 = datetime.now(ctx.tz).replace(hour=0, minute=0, second=0, microsecond=0)
    start, end = (
        day0.astimezone(ZoneInfo("UTC")),
        (day0 + timedelta(days=1)).astimezone(ZoneInfo("UTC")),
    )
    accts = accounts_svc.list_accounts(db, ctx.workspace.id)
    today: dict[uuid.UUID, Counter[str]] = defaultdict(Counter)
    for acct_id, state in db.execute(
        select(Publication.social_account_id, Publication.state).where(
            Publication.workspace_id == ctx.workspace.id,
            Publication.scheduled_at >= start,
            Publication.scheduled_at < end,
        )
    ):
        today[acct_id][state] += 1
    rows = []
    for a in accts:
        c = today[a.id]
        done = c[PubState.PUBLISHED]
        planned = done + sum(
            c[s]
            for s in (
                PubState.SCHEDULED,
                PubState.RETRY_WAIT,
                PubState.DEFERRED,
                PubState.PUBLISHING,
            )
        )
        rows.append(
            {
                "acct": sid(a.id),
                "p": a.platform,
                "handle": a.handle,
                "done": done,
                "planned": planned,
                "min": a.daily_minimum,
                "short": max(0, a.daily_minimum - planned),
                **({"state": a.status} if a.status != AccountStatus.ACTIVE else {}),
                **({"dry": True} if accounts_svc.is_dry_run(a) else {}),
            }
        )
    attention: list[dict[str, Any]] = []
    for p in db.scalars(
        select(Publication)
        .where(
            Publication.workspace_id == ctx.workspace.id,
            Publication.state.in_([PubState.FAILED, PubState.PAUSED, PubState.DEFERRED]),
        )
        .order_by(Publication.updated_at.desc())
        .limit(10)
    ):
        attention.append(
            {
                "pub": sid(p.id),
                "post": sid(p.post_id),
                "p": p.platform,
                "state": p.state,
                "why": (p.state_reason or p.last_error_code or "")[:120],
                **({"next": local(ctx, p.next_attempt_at)} if p.state == PubState.DEFERRED else {}),
            }
        )
    for a in accts:
        if a.status == AccountStatus.NEEDS_REAUTH:
            attention.append(
                {
                    "acct": sid(a.id),
                    "handle": a.handle,
                    "state": "needs_reauth",
                    "why": "reconnect in Accounts",
                }
            )
    ks = global_kill_switch(db)["enabled"] or ctx.workspace.kill_switch
    return {
        "mode": get_settings().postpilot_mode,
        "tz": str(ctx.tz),
        "now": local(ctx, now),
        **({"KILL_SWITCH": True} if ks else {}),
        "today": rows,
        "attention": attention,
        "health": {
            "dispatcher_s": _heartbeat_age(db, "dispatcher"),
            "worker_s": _heartbeat_age(db, "worker"),
        },
    }


# --- accounts -------------------------------------------------------------------------------------
def list_accounts(ctx: OpCtx) -> dict[str, Any]:
    ctx.need(Perm.ACCOUNTS_READ)
    out = []
    for a in accounts_svc.list_accounts(ctx.db, ctx.workspace.id):
        row: dict[str, Any] = {
            "id": sid(a.id),
            "p": a.platform,
            "handle": a.handle,
            "mode": a.mode,
            "dry": accounts_svc.is_dry_run(a),
            "status": a.status,
            "min": a.daily_minimum,
            "warn": a.warn_above,
        }
        if a.is_demo:
            row["demo"] = True
        if (a.platform_meta or {}).get("api_audit"):
            row["review"] = a.platform_meta["api_audit"]
        if a.status_reason:
            row["why"] = a.status_reason[:120]
        out.append(row)
    hint = None
    if not out:
        hint = "No accounts yet. Connect one in the web UI (Accounts) or create a demo account."
    return {"accounts": out, **({"hint": hint} if hint else {})}


# --- content --------------------------------------------------------------------------------------
def add_content(ctx: OpCtx, items: list[dict[str, Any]]) -> dict[str, Any]:
    """Create posts from uploaded media ids or server paths, with optional per-platform captions."""
    ctx.need(Perm.CONTENT_WRITE)
    if not items:
        raise Problem(422, "items_required", "Give at least one item")
    batch_id = f"b_{uuid.uuid4().hex[:12]}" if len(items) > 1 else None
    created = []
    for i, it in enumerate(items):
        media_ids: list[uuid.UUID] = []
        for ref in it.get("media_ids") or ([it["media_id"]] if it.get("media_id") else []):
            from app.db.models import MediaAsset

            media_ids.append(resolve(ctx, MediaAsset, ref, "Media").id)
        for path in it.get("paths") or ([it["path"]] if it.get("path") else []):
            asset = media.ingest_path(
                ctx.db, ctx.workspace.id, path, ctx.actor, created_by=ctx.user_id
            )
            media_ids.append(asset.id)
        if it.get("url") or it.get("urls"):
            raise Problem(
                501,
                "url_import_not_ready",
                "URL import arrives with the media pipeline (stage 4)",
                hint="Upload with POST /api/v1/media or `postpilot push <file>` for now.",
            )
        if not media_ids:
            raise Problem(422, "media_required", f"item {i}: give media_id(s) or path(s)")
        post, warnings = posts.create_post(
            ctx.db,
            ctx.workspace,
            ctx.actor,
            media_ids=list(media_ids),
            variants=it.get("captions") or {},
            title_internal=it.get("title"),
            tags=it.get("tags"),
            source=ctx.source,
            created_by=ctx.user_id,
            batch_id=batch_id,
        )
        created.append(
            {
                "post": sid(post.id),
                "kind": post.kind,
                "status": post.status,
                **({"warnings": warnings} if warnings else {}),
            }
        )
    return {"created": created, **({"batch": batch_id} if batch_id else {})}


def write_captions(
    ctx: OpCtx, post_ref: str, captions: dict[str, dict[str, Any]]
) -> dict[str, Any]:
    ctx.need(Perm.CONTENT_WRITE)
    post = resolve(ctx, Post, post_ref, "Post")
    post = posts.get_post(ctx.db, ctx.workspace.id, post.id)
    warnings = posts.set_variants(ctx.db, post, dict(captions), ctx.actor)
    ctx.db.commit()
    lengths = {}
    for v in post.variants:
        text = posts.render_caption(v.caption, v.hashtags)
        lim = posts.LIMITS.get(v.platform, {}).get("caption")
        lengths[v.platform] = f"{len(text)}/{lim}" if lim else len(text)
    return {"post": sid(post.id), "chars": lengths, **({"warnings": warnings} if warnings else {})}


# --- publishing -----------------------------------------------------------------------------------
POST_ACTIONS = ("post_now", "cancel", "pause", "resume", "retry", "skip")


def _target_accounts(ctx: OpCtx, post: Post, accounts: list[str] | None) -> list[SocialAccount]:
    if accounts:
        return [resolve(ctx, SocialAccount, a, "Account") for a in accounts]
    platforms = {v.platform for v in post.variants}
    active = [
        a
        for a in accounts_svc.list_accounts(ctx.db, ctx.workspace.id)
        if a.status == AccountStatus.ACTIVE and (not platforms or a.platform in platforms)
    ]
    if post.kind == "carousel":
        active = [a for a in active if a.platform != "youtube"]
    if not active:
        raise Problem(
            422,
            "no_target_accounts",
            "No active accounts match this post",
            hint="Pass accounts=[...] (see list_accounts) or connect an account.",
        )
    return active


def change_post(
    ctx: OpCtx,
    action: str,
    posts_refs: list[str],
    accounts: list[str] | None = None,
    confirm: bool = False,
) -> dict[str, Any]:
    if action not in POST_ACTIONS:
        raise Problem(422, "unknown_action", f"action must be one of {', '.join(POST_ACTIONS)}")
    ctx.need(Perm.PUBLISH_NOW if action == "post_now" else Perm.SCHEDULE_WRITE)
    if action == "cancel" and len(posts_refs) > 1 and not confirm:
        raise Problem(
            409, "confirm_required", f"Cancelling {len(posts_refs)} posts needs confirm=true"
        )
    results = []
    for ref in posts_refs:
        post = resolve(ctx, Post, ref, "Post")
        post = posts.get_post(ctx.db, ctx.workspace.id, post.id)
        if action == "post_now":
            targets = _target_accounts(ctx, post, accounts)
            pubs = publisher.post_now(
                ctx.db, ctx.workspace, post, [a.id for a in targets], ctx.actor
            )
        else:
            q = select(Publication).where(Publication.post_id == post.id)
            if accounts:
                ids = [resolve(ctx, SocialAccount, a, "Account").id for a in accounts]
                q = q.where(Publication.social_account_id.in_(ids))
            pubs = []
            for pub in ctx.db.scalars(q):
                try:
                    pubs.append(publisher.change_publication(ctx.db, pub, action, ctx.actor))
                except Problem as prob:
                    results.append({"pub": sid(pub.id), "skipped": prob.detail})
        ctx.db.expire_all()
        for pub in pubs:
            fresh = ctx.db.get(Publication, pub.id)
            assert fresh is not None
            p = fresh
            row: dict[str, Any] = {
                "post": sid(p.post_id),
                "pub": sid(p.id),
                "p": p.platform,
                "state": p.state,
            }
            if p.remote_url:
                row["url"] = p.remote_url
            if p.dry_run:
                row["dry"] = True
            if p.state_reason and p.state != PubState.PUBLISHED:
                row["why"] = p.state_reason[:160]
            if p.warnings:
                row["warnings"] = p.warnings
            results.append(row)
    return {"results": results}


def get_post(ctx: OpCtx, post_ref: str) -> dict[str, Any]:
    ctx.need(Perm.CONTENT_READ)
    post = resolve(ctx, Post, post_ref, "Post")
    post = posts.get_post(ctx.db, ctx.workspace.id, post.id)
    pubs = ctx.db.scalars(select(Publication).where(Publication.post_id == post.id))
    return {
        "post": sid(post.id),
        "status": post.status,
        "kind": post.kind,
        "title": post.title_internal,
        "media": [
            {"id": sid(pm.asset_id), "kind": pm.asset.kind, "ms": pm.asset.duration_ms}
            for pm in post.media
        ],
        "captions": {
            v.platform: {
                k: val
                for k, val in {
                    "title": v.title,
                    "caption": v.caption,
                    "hashtags": v.hashtags,
                    "first_comment": v.first_comment,
                    "options": v.options,
                }.items()
                if val
            }
            for v in post.variants
        },
        "pubs": [
            {
                "pub": sid(p.id),
                "acct": sid(p.social_account_id),
                "p": p.platform,
                "state": p.state,
                "at": local(ctx, p.scheduled_at),
                **({"url": p.remote_url} if p.remote_url else {}),
            }
            for p in pubs
        ],
    }
