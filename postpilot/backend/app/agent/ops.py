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
from app.domain.slots import DEFAULT_OFFSETS, default_template
from app.permissions import Perm
from app.services import accounts as accounts_svc
from app.services import audit, imports, media, posts, publisher, renditions, scheduling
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
                "runway_d": scheduling.runway(db, ctx.workspace, a)["days"],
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
        **({"short_next_7d": short} if (short := _short_days(ctx, days=7)[:8]) else {}),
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
        if a.platform == "tiktok" and a.mode != "inbox":
            ps = (a.platform_meta or {}).get("post_settings")
            # TikTok needs the user's own privacy choice; without it live posts fail.
            row["tiktok"] = ps["privacy_level"] if ps else "settings_needed_in_web_ui"
        out.append(row)
    hint = None
    if not out:
        hint = "No accounts yet. Connect one in the web UI (Accounts) or create a demo account."
    return {"accounts": out, **({"hint": hint} if hint else {})}


# --- content --------------------------------------------------------------------------------------
def add_content(ctx: OpCtx, items: list[dict[str, Any]]) -> dict[str, Any]:
    """Create posts from media ids, server paths, URLs (incl. Drive/Dropbox share links) or
    bundle folders, with optional per-platform captions."""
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
        for url in it.get("urls") or ([it["url"]] if it.get("url") else []):
            asset = imports.import_url(
                ctx.db, ctx.workspace, url, ctx.actor, created_by=ctx.user_id
            )
            media_ids.append(asset.id)
        if it.get("bundle"):
            if media_ids:
                raise Problem(422, "bundle_alone", f"item {i}: a bundle is a whole post")
            folder = imports.check_root(str(it["bundle"]))
            post, warnings = imports.import_bundle(
                ctx.db,
                ctx.workspace,
                folder,
                ctx.actor,
                source=ctx.source,
                created_by=ctx.user_id,
                batch_id=batch_id,
            )
            if it.get("captions"):
                warnings += posts.set_variants(ctx.db, post, dict(it["captions"]), ctx.actor)
                ctx.db.commit()
        else:
            if not media_ids:
                raise Problem(
                    422,
                    "media_required",
                    f"item {i}: give media_id(s), path(s), url(s) or a bundle folder",
                )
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
        blocked = {
            p: "; ".join(x.message for x in renditions.check(post, p) if not x.fixable)
            for p in ("youtube", "instagram", "tiktok")
        }
        created.append(
            {
                "post": sid(post.id),
                "kind": post.kind,
                "status": post.status,
                **({"warnings": warnings} if warnings else {}),
                **(
                    {"cant_post_to": {p: w for p, w in blocked.items() if w}}
                    if any(blocked.values())
                    else {}
                ),
            }
        )
    return {"created": created, **({"batch": batch_id} if batch_id else {})}


def write_captions(
    ctx: OpCtx,
    post_ref: str,
    captions: dict[str, dict[str, Any]] | None = None,
    auto: bool = False,
    instructions: str | None = None,
    platforms: list[str] | None = None,
) -> dict[str, Any]:
    ctx.need(Perm.CONTENT_WRITE)
    post = resolve(ctx, Post, post_ref, "Post")
    post = posts.get_post(ctx.db, ctx.workspace.id, post.id)
    warnings: list[str] = []
    if auto:
        from app.services import ai

        ai.generate(
            ctx.db, ctx.workspace, post, platforms, instructions=instructions, actor=ctx.actor
        )
    if captions:
        warnings = posts.set_variants(ctx.db, post, dict(captions), ctx.actor)
    if not auto and not captions:
        raise Problem(422, "nothing_to_write", "Give captions, or auto=true for AI captions")
    ctx.db.commit()
    post = posts.get_post(ctx.db, ctx.workspace.id, post.id)
    lengths = {}
    for v in post.variants:
        text = posts.render_caption(v.caption, v.hashtags)
        lim = posts.LIMITS.get(v.platform, {}).get("caption")
        lengths[v.platform] = f"{len(text)}/{lim}" if lim else len(text)
    return {"post": sid(post.id), "chars": lengths, **({"warnings": warnings} if warnings else {})}


# --- publishing -----------------------------------------------------------------------------------
POST_ACTIONS = ("post_now", "cancel", "pause", "resume", "retry", "skip", "reschedule", "undo")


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
    posts_refs: list[str] | None = None,
    accounts: list[str] | None = None,
    confirm: bool = False,
    at: str | None = None,
    batch: str | None = None,
) -> dict[str, Any]:
    if action not in POST_ACTIONS:
        raise Problem(422, "unknown_action", f"action must be one of {', '.join(POST_ACTIONS)}")
    ctx.need(Perm.PUBLISH_NOW if action == "post_now" else Perm.SCHEDULE_WRITE)
    if action == "undo":
        if not batch:
            raise Problem(422, "batch_required", "undo needs batch=<batch id>")
        res = scheduling.undo_batch(ctx.db, ctx.workspace, batch, ctx.actor)
        ctx.db.commit()
        return {"undone": batch, **res}
    refs = list(posts_refs or [])
    if batch:
        refs += [sid(p.id) or "" for p in _batch_posts(ctx, batch)]
    if not refs:
        raise Problem(422, "posts_required", "Give posts=[...] or batch=...")
    if action == "cancel" and len(refs) > 1 and not confirm:
        raise Problem(409, "confirm_required", f"Cancelling {len(refs)} posts needs confirm=true")
    when = parse_time(ctx, at) if at else None
    if action == "reschedule" and when is None:
        raise Problem(422, "at_required", "reschedule needs at=<local time, e.g. 2027-06-08 18:30>")
    results: list[dict[str, Any]] = []
    for ref in refs:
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
                    if action == "reschedule":
                        assert when is not None
                        pubs.append(
                            scheduling.reschedule(ctx.db, ctx.workspace, pub, when, ctx.actor)
                        )
                    else:
                        pubs.append(publisher.change_publication(ctx.db, pub, action, ctx.actor))
                except Problem as prob:
                    results.append({"pub": sid(pub.id), "skipped": prob.detail})
            ctx.db.commit()
        ctx.db.expire_all()
        for pub in pubs:
            fresh = ctx.db.get(Publication, pub.id)
            assert fresh is not None
            results.append(_pub_row(ctx, fresh))
    return {"results": results}


def _pub_row(ctx: OpCtx, p: Publication) -> dict[str, Any]:
    row: dict[str, Any] = {
        "post": sid(p.post_id),
        "pub": sid(p.id),
        "p": p.platform,
        "state": p.state,
    }
    if p.state not in (PubState.PUBLISHED, PubState.PUBLISHING):
        row["at"] = local(ctx, p.scheduled_at)
    if p.remote_url:
        row["url"] = p.remote_url
    if p.dry_run:
        row["dry"] = True
    if p.state_reason and p.state != PubState.PUBLISHED:
        row["why"] = p.state_reason[:160]
    if p.warnings:
        row["warnings"] = p.warnings
    return row


def _batch_posts(ctx: OpCtx, batch: str) -> list[Post]:
    """Posts created together (add_content) or scheduled together (schedule)."""
    created = list(
        ctx.db.scalars(
            select(Post)
            .where(Post.workspace_id == ctx.workspace.id, Post.batch_id == batch)
            .order_by(Post.created_at)
        )
    )
    if created:
        return created
    ids = list(
        dict.fromkeys(
            ctx.db.scalars(
                select(Publication.post_id)
                .where(Publication.workspace_id == ctx.workspace.id, Publication.batch_id == batch)
                .order_by(Publication.scheduled_at)
            )
        )
    )
    if not ids:
        raise Problem(404, "batch_not_found", f"Batch '{batch}' not found")
    by_id = {p.id: p for p in ctx.db.scalars(select(Post).where(Post.id.in_(ids)))}
    return [by_id[i] for i in ids]


def parse_time(ctx: OpCtx, text: str) -> datetime:
    """ISO time; without an offset it is read as the workspace's local time."""
    try:
        dt = datetime.fromisoformat(text.strip().replace("Z", "+00:00"))
    except ValueError as exc:
        raise Problem(
            422, "bad_time", f"Can't read time '{text}'", hint="Use e.g. 2027-06-08 18:30"
        ) from exc
    if dt.tzinfo is None:
        from app.domain.slots import to_utc

        return to_utc(dt.date(), dt.time(), ctx.tz)
    return dt


# --- scheduling -----------------------------------------------------------------------------------
def _day_label(d: Any) -> str:
    return f"{d:%a %m/%d}"


def schedule(
    ctx: OpCtx,
    posts_refs: list[str] | None = None,
    batch: str | None = None,
    mode: str = "queue",
    queue: str | None = None,
    accounts: list[str] | None = None,
    at: str | None = None,
    start: str | None = None,
    end: str | None = None,
    min_gap_minutes: int = 60,
    preview: bool = False,
) -> dict[str, Any]:
    ctx.need(Perm.SCHEDULE_WRITE)
    refs = list(posts_refs or [])
    post_list = [
        posts.get_post(ctx.db, ctx.workspace.id, resolve(ctx, Post, r, "Post").id) for r in refs
    ]
    if batch:
        post_list += _batch_posts(ctx, batch)
    if not post_list:
        raise Problem(422, "posts_required", "Give posts=[...] or batch=...")
    accts = [resolve(ctx, SocialAccount, a, "Account") for a in accounts] if accounts else None
    if mode == "queue":
        q = scheduling.get_queue(ctx.db, ctx.workspace, queue)
        plan = scheduling.plan_queue(ctx.db, ctx.workspace, post_list, q, accts)
    elif mode == "at":
        if not at:
            raise Problem(422, "at_required", "mode=at needs at=<time>")
        plan = scheduling.plan_at(
            ctx.db,
            ctx.workspace,
            post_list,
            accts or scheduling.active_accounts(ctx.db, ctx.workspace),
            parse_time(ctx, at),
        )
    elif mode == "spread":
        if not (start and end):
            raise Problem(422, "range_required", "mode=spread needs start and end")
        plan = scheduling.plan_spread(
            ctx.db,
            ctx.workspace,
            post_list,
            accts or scheduling.active_accounts(ctx.db, ctx.workspace),
            parse_time(ctx, start),
            parse_time(ctx, end),
            min_gap_minutes,
        )
    else:
        raise Problem(422, "unknown_mode", "mode must be queue, at or spread")
    batch_id = None
    if preview:
        ctx.db.rollback()
    elif plan.assignments:
        batch_id = scheduling.new_batch_id()
        scheduling.commit(ctx.db, ctx.workspace, plan, ctx.actor, batch_id=batch_id)
        ctx.db.commit()
    per_day: dict[str, Counter[str]] = defaultdict(Counter)
    for x in sorted(plan.assignments, key=lambda x: x.at):
        per_day[_day_label(x.at.astimezone(ctx.tz))][x.platform] += 1
    out: dict[str, Any] = {
        "preview": preview,
        "booked": len(plan.assignments),
        "per_day": {d: dict(c) for d, c in per_day.items()},
    }
    if plan.assignments:
        out["first"] = local(ctx, min(x.at for x in plan.assignments))
        out["last"] = local(ctx, max(x.at for x in plan.assignments))
    if batch_id:
        out["batch"] = batch_id
        out["undo"] = f"change_post(action='undo', batch='{batch_id}')"
    if plan.skipped:
        out["skipped"] = [
            {"post": sid(x["post"]), "acct": sid(x["account"]), "why": x["why"]}
            for x in plan.skipped[:10]
        ]
        if len(plan.skipped) > 10:
            out["skipped_more"] = len(plan.skipped) - 10
    if plan.warnings:
        out["warnings"] = plan.warnings[:10]
    if not preview:
        short = _short_days(ctx, days=7)
        if short:
            out["short_days"] = short
    return out


def _short_days(ctx: OpCtx, days: int = 7, start_day: Any = None) -> list[str]:
    return [
        f"{_day_label(d.day)} {d.platform} @{d.handle} {d.planned}/{d.minimum}"
        for d in scheduling.coverage(ctx.db, ctx.workspace, start_day=start_day, days=days)
        if d.short
    ][:20]


def get_schedule(
    ctx: OpCtx, from_day: str | None = None, days: int = 7, detail: bool = False
) -> dict[str, Any]:
    """Counts per day per platform vs the minimum; items only with detail=True."""
    ctx.need(Perm.CONTENT_READ)
    from datetime import date as _date

    days = max(1, min(days, 31))
    first = _date.fromisoformat(from_day) if from_day else utcnow().astimezone(ctx.tz).date()
    cov = scheduling.coverage(ctx.db, ctx.workspace, start_day=first, days=days)
    grid: dict[str, dict[str, str]] = defaultdict(dict)
    short = []
    for d in cov:
        key = (
            d.platform if d.platform not in grid[_day_label(d.day)] else f"{d.platform}@{d.handle}"
        )
        grid[_day_label(d.day)][key] = f"{d.planned}/{d.minimum}"
        if d.short:
            short.append(f"{_day_label(d.day)} {d.platform} @{d.handle} {d.planned}/{d.minimum}")
    out: dict[str, Any] = {"tz": str(ctx.tz), "days": dict(grid), "short": short[:30]}
    if len(short) > 30:
        out["short_more"] = len(short) - 30
    if detail:
        from app.domain.slots import day_bounds

        lo, _ = day_bounds(first, ctx.tz)
        _, hi = day_bounds(first + timedelta(days=days - 1), ctx.tz)
        rows = ctx.db.execute(
            select(Publication, Post)
            .join(Post, Post.id == Publication.post_id)
            .where(
                Publication.workspace_id == ctx.workspace.id,
                Publication.scheduled_at >= lo,
                Publication.scheduled_at < hi,
                Publication.state.not_in([PubState.CANCELED, PubState.SKIPPED]),
            )
            .order_by(Publication.scheduled_at)
            .limit(200)
        ).all()
        out["items"] = [
            {
                "at": local(ctx, p.scheduled_at),
                "p": p.platform,
                "post": sid(post.id),
                "title": (post.title_internal or "")[:40],
                "state": p.state,
            }
            for p, post in rows
        ]
    runway = {}
    for a in scheduling.active_accounts(ctx.db, ctx.workspace):
        runway[f"{a.platform}@{a.handle}"] = scheduling.runway(ctx.db, ctx.workspace, a)["days"]
    out["runway_days"] = runway
    return out


WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


def _queue_view(ctx: OpCtx, q: Any) -> dict[str, Any]:
    by_day: dict[str, list[str]] = defaultdict(list)
    for s in q.slots:
        by_day[WEEKDAYS[s.weekday]].append(s.local_time)
    accts = scheduling.queue_accounts(ctx.db, q)
    return {
        "queue": q.name,
        "tz": str(scheduling.queue_tz(ctx.workspace, q)),
        **({"paused": True} if q.paused else {}),
        "slots": {d: by_day[d] for d in WEEKDAYS if by_day.get(d)},
        "accounts": [
            {
                "id": sid(a.id),
                "p": a.platform,
                "handle": a.handle,
                "offset": scheduling.offset_for(q, a),
                "min": a.daily_minimum,
                "warn": a.warn_above,
            }
            for a in accts
        ],
        "queues": [x.name for x in scheduling.list_queues(ctx.db, ctx.workspace)],
    }


def _parse_slots(slots: list[Any]) -> list[tuple[int, str]]:
    """Accepts "Mon 07:30", "daily 07:30", "weekdays 07:30", "weekends 09:30" or
    {"weekday": 0, "time": "07:30"}."""
    out: list[tuple[int, str]] = []
    groups = {
        "daily": range(7),
        "weekdays": range(5),
        "weekends": range(5, 7),
        **{d.lower(): [i] for i, d in enumerate(WEEKDAYS)},
    }
    for s in slots:
        if isinstance(s, dict):
            out.append((int(s["weekday"]), str(s["time"])))
            continue
        word, _, t = str(s).strip().partition(" ")
        days = groups.get(word.lower()[:8]) or groups.get(word.lower()[:3])
        if days is None or not t:
            raise Problem(
                422,
                "bad_slot",
                f"Can't read slot '{s}'",
                hint="Use e.g. 'Mon 07:30' or 'daily 18:30'",
            )
        out.extend((d, t.strip()) for d in days)
    return out


def set_queue(
    ctx: OpCtx,
    queue: str | None = None,
    slots: list[Any] | None = None,
    offsets: dict[str, int] | None = None,
    accounts: list[str] | None = None,
    daily_minimum: dict[str, int] | int | None = None,
    warn_above: dict[str, int] | int | None = None,
    paused: bool | None = None,
    timezone: str | None = None,
    create: bool = False,
) -> dict[str, Any]:
    """View (no changes given) or edit a queue and the accounts' daily minimum / warning level."""
    changing = any(
        x is not None
        for x in (slots, offsets, accounts, daily_minimum, warn_above, paused, timezone)
    )
    if changing or create:
        ctx.need(Perm.SCHEDULE_WRITE)
    else:
        ctx.need(Perm.CONTENT_READ)
    if create:
        from app.db.models import Queue

        if not queue:
            raise Problem(422, "name_required", "create=true needs queue=<name>")
        q = Queue(workspace_id=ctx.workspace.id, name=queue, offsets=dict(DEFAULT_OFFSETS))
        ctx.db.add(q)
        ctx.db.flush()
        ctx.db.refresh(q)
        if slots is None:
            slots = [{"weekday": wd, "time": t} for wd, t in default_template()]
    else:
        q = scheduling.get_queue(ctx.db, ctx.workspace, queue)
    moved = 0
    if changing or create:
        offs = None
        if offsets is not None:
            offs = dict(q.offsets or {})
            for k, v in offsets.items():
                key = (
                    k
                    if k in ("youtube", "instagram", "tiktok")
                    else str(resolve(ctx, SocialAccount, k, "Account").id)
                )
                offs[key] = int(v)
        acct_ids = (
            [resolve(ctx, SocialAccount, a, "Account").id for a in accounts]
            if accounts is not None
            else None
        )
        scheduling.update_queue(
            ctx.db,
            ctx.workspace,
            q,
            ctx.actor,
            timezone=timezone,
            paused=paused,
            offsets=offs,
            slots=_parse_slots(slots) if slots is not None else None,
            accounts=acct_ids,
        )
        for field, val in (("daily_minimum", daily_minimum), ("warn_above", warn_above)):
            if val is None:
                continue
            for a in scheduling.queue_accounts(ctx.db, q):
                n = val if isinstance(val, int) else val.get(a.platform, val.get(sid(a.id) or ""))
                if n is not None:
                    accounts_svc.update_account(ctx.db, a, {field: int(n)}, ctx.actor)
        moved = scheduling.recompute_queue(ctx.db, ctx.workspace, q)
        ctx.db.commit()
    out = _queue_view(ctx, q)
    if moved:
        out["moved"] = moved
    return out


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


# --- analytics -----------------------------------------------------------------------------------
def analytics(
    ctx: OpCtx,
    days: int = 28,
    platform: str | None = None,
    evergreen_fill: bool | None = None,
    evergreen_rule: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compact performance summary: totals vs the previous period, top posts, best times,
    per-platform numbers and the evergreen setup. Optionally turn evergreen fill on/off or add
    an evergreen rule."""
    from app.services import analytics as an
    from app.services import evergreen as eg

    ctx.need(Perm.ANALYTICS_READ)
    ws = ctx.workspace
    if evergreen_fill is not None or evergreen_rule:
        ctx.need(Perm.SCHEDULE_WRITE)
        if evergreen_rule:
            eg.create_rule(ctx.db, ws, evergreen_rule, ctx.actor)
        if evergreen_fill is not None:
            eg.set_fill(ctx.db, ws, evergreen_fill, ctx.actor)
    ov = an.overview(ctx.db, ws, days, platform=platform)
    top = an.top_posts(ctx.db, ws, days, limit=5, platform=platform)["posts"]
    bt = an.best_times(ctx.db, ws, platform=platform)
    pf = an.platforms(ctx.db, ws, days)["platforms"]
    out: dict[str, Any] = {
        "days": days,
        "totals": {k: ov["totals"][k] for k in ("posts", "views", "likes", "engagement")},
        "vs_prev": ov["change"],
        "top": [
            {
                "post": sid(p["post_id"]),
                "p": p["platform"],
                "title": (p["title"] or "")[:60],
                "views": p["views"],
                "eng": p["engagement"],
                "url": p["url"],
            }
            for p in top
        ],
        "platforms": [
            {
                "p": x["platform"],
                "posts": x["posts"],
                "views": x["views"],
                "avg": x["avg_views"],
                "eng": x["engagement"],
            }
            for x in pf
        ],
        "best_times": [b["label"] for b in bt.get("best", [])] if bt["enough"] else bt["message"],
        "evergreen": {
            "fill": eg.enabled(ws),
            "rules": [
                {
                    "id": sid(r.id),
                    "name": r.name,
                    "p": r.platforms or "all",
                    "metric": r.metric,
                    "top_pct": 100 - r.min_percentile,
                    "cooldown_d": r.cooldown_days,
                    "max": r.max_recycles,
                    "on": r.active,
                }
                for r in eg.list_rules(ctx.db, ws)
            ],
        },
    }
    if ov["simulated"]:
        out["note"] = "simulated dry-run numbers (no live accounts in this period)"
    return out


# --- find / audit --------------------------------------------------------------------------------
def find(
    ctx: OpCtx,
    text: str | None = None,
    status: str | None = None,
    tag: str | None = None,
    platform: str | None = None,
    limit: int = 20,
) -> dict[str, Any]:
    """Search posts by text (title, captions), status, tag or platform."""
    from sqlalchemy import or_

    from app.db.models import PostVariant

    ctx.need(Perm.CONTENT_READ)
    q = select(Post).where(Post.workspace_id == ctx.workspace.id)
    if status:
        q = q.where(Post.status == status)
    if text or platform:
        sub = select(PostVariant.post_id)
        if text:
            like = f"%{text}%"
            sub = sub.where(or_(PostVariant.caption.ilike(like), PostVariant.title.ilike(like)))
        if platform:
            sub = sub.where(PostVariant.platform == platform)
        cond: Any = Post.id.in_(sub)
        if text:
            cond = or_(cond, Post.title_internal.ilike(f"%{text}%"))
        q = q.where(cond)
    rows = list(ctx.db.scalars(q.order_by(Post.created_at.desc()).limit(200)))
    if tag:
        rows = [p for p in rows if tag.lower() in {t.lower() for t in p.tags or []}]
    out = []
    for p in rows[: max(1, min(limit, 100))]:
        out.append(
            {
                "post": sid(p.id),
                "title": (p.title_internal or "")[:60],
                "status": p.status,
                "kind": p.kind,
                "created": local(ctx, p.created_at),
                **({"tags": p.tags} if p.tags else {}),
                **({"rejected": p.rejected_reason} if p.rejected_reason else {}),
            }
        )
    return {"posts": out, "more": len(rows) > len(out)}


def audit_log(
    ctx: OpCtx, action: str | None = None, entity: str | None = None, limit: int = 30
) -> dict[str, Any]:
    """Recent audit entries (who did what), newest first."""
    from app.db.models import AuditLog

    ctx.need(Perm.AUDIT_READ)
    q = select(AuditLog).where(AuditLog.workspace_id == ctx.workspace.id)
    if action:
        q = q.where(AuditLog.action.startswith(action))
    if entity:
        q = q.where(AuditLog.entity_id.like(f"%{entity}"))
    rows = ctx.db.scalars(q.order_by(AuditLog.at.desc()).limit(max(1, min(limit, 200))))
    return {
        "entries": [
            {
                "at": local(ctx, r.at),
                "action": r.action,
                "by": r.actor_label or r.actor_type,
                **({"on": f"{r.entity_type}:{sid(r.entity_id)}"} if r.entity_id else {}),
                **({"after": r.after} if r.after else {}),
            }
            for r in rows
        ]
    }
