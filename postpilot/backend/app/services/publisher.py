"""Publishing engine (PLAN.md 4.3).

Guarantees:
- One publication per (post, account, generation); claimed with a compare-and-set lease.
- Progress is checkpointed in the DB before every next external call; a crashed run resumes
  from the last durable phase and adapters reconcile with the platform before repeating anything.
- Typed errors decide what happens next: Transient -> backoff, RateLimited -> defer to the
  platform's next window (not counted as a failure), Auth -> pause + needs_reauth,
  Permanent -> failed.
- The kill switch (global, workspace) and account pause are re-checked right before publishing.
"""

from __future__ import annotations

import hashlib
import os
import random
import socket
import uuid
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.errors import Problem
from app.core.logging import get_logger
from app.core.timeutil import utcnow
from app.db import session as db_session
from app.db.models import (
    ACTIVE_PUB_STATES,
    TERMINAL_PUB_STATES,
    AccountStatus,
    Post,
    PostStatus,
    PostVariant,
    Publication,
    PublishAttempt,
    PubState,
    SocialAccount,
    Workspace,
)
from app.platforms import registry
from app.platforms.base import (
    AccountInfo,
    AuthError,
    MediaRef,
    PermanentError,
    PlatformError,
    PublishContext,
    RateLimitedError,
    TransientError,
)
from app.services import accounts as accounts_svc
from app.services import audit, posts, quotas, renditions
from app.services.system import global_kill_switch
from app.storage import get_storage

log = get_logger(__name__)

WORKER_ID = f"{socket.gethostname()}:{os.getpid()}"
DUE_TOLERANCE = timedelta(seconds=5)
CLAIMABLE = (PubState.SCHEDULED, PubState.RETRY_WAIT, PubState.DEFERRED, PubState.PUBLISHING)


def idempotency_key(post_id: uuid.UUID, account_id: uuid.UUID, generation: int) -> str:
    return hashlib.sha256(f"{post_id}|{account_id}|{generation}".encode()).hexdigest()[:40]


def backoff(attempt: int) -> timedelta:
    """Exponential backoff with full jitter: 30s, 1m, 2m ... capped at 1h (minimum 15s)."""
    ceiling = min(3600.0, 30.0 * 2 ** max(0, attempt - 1))
    return timedelta(seconds=max(15.0, random.uniform(0, ceiling)))  # noqa: S311 - jitter


# --- creating publications ---------------------------------------------------------------------
def _check_can_publish(db: Session, ws: Workspace, post: Post) -> None:
    if not post.approved_at:
        raise Problem(
            409,
            "post_not_approved",
            "This post needs approval before it can publish",
            hint="An Owner or Approver can approve it (approval is on for this workspace).",
        )


def _account_ok(acct: SocialAccount, post: Post) -> None:
    if acct.status == AccountStatus.DISABLED:
        raise Problem(409, "account_disabled", f"@{acct.handle} is disconnected")
    # Media fit (length, image count, ...) is checked when the media is prepared, so an unfixable
    # file fails with a clear media_invalid error; carousels reach YouTube as slideshows.


def upsert_publications(
    db: Session,
    post: Post,
    account_list: Iterable[SocialAccount],
    at: datetime,
    *,
    batch_id: str | None = None,
    generation: int = 0,
) -> list[Publication]:
    out: list[Publication] = []
    for acct in account_list:
        _account_ok(acct, post)
        pub = db.scalar(
            select(Publication).where(
                Publication.post_id == post.id,
                Publication.social_account_id == acct.id,
                Publication.generation == generation,
            )
        )
        if pub is None:
            pub = Publication(
                workspace_id=post.workspace_id,
                post_id=post.id,
                social_account_id=acct.id,
                platform=acct.platform,
                generation=generation,
                scheduled_at=at,
                next_attempt_at=at,
                state=PubState.SCHEDULED,
                idempotency_key=idempotency_key(post.id, acct.id, generation),
                dry_run=accounts_svc.is_dry_run(acct),
                batch_id=batch_id,
                checkpoint={},
                warnings=[],
            )
            db.add(pub)
        elif pub.state == PubState.PUBLISHED:
            raise Problem(
                409,
                "already_published",
                f"Already published to @{acct.handle}",
                hint="Use repost to publish it again as a new generation.",
                publication_id=str(pub.id),
            )
        elif pub.state == PubState.PUBLISHING:
            pass  # in flight: leave it alone
        else:  # scheduled, waiting, paused, failed, canceled, skipped -> (re)schedule
            pub.scheduled_at = at
            pub.next_attempt_at = at
            pub.state = PubState.SCHEDULED
            pub.state_reason = None
            if pub.attempt_count and pub.last_error_code:
                pub.attempt_count = 0
            pub.batch_id = batch_id or pub.batch_id
        out.append(pub)
    db.flush()
    return out


def post_now(
    db: Session,
    ws: Workspace,
    post: Post,
    account_ids: list[uuid.UUID | str],
    actor: audit.Actor,
) -> list[Publication]:
    _check_can_publish(db, ws, post)
    if global_kill_switch(db)["enabled"] or ws.kill_switch:
        raise Problem(
            409,
            "kill_switch_on",
            "Publishing is halted by the kill switch",
            hint="Turn the kill switch off in Settings to publish.",
        )
    if not account_ids:
        raise Problem(422, "accounts_required", "Choose at least one account")
    accts = [accounts_svc.get_account(db, ws.id, a) for a in account_ids]
    for a in accts:
        if a.status == AccountStatus.NEEDS_REAUTH:
            raise Problem(409, "account_needs_reauth", f"@{a.handle} needs to be reconnected")
        if a.status == AccountStatus.PAUSED:
            raise Problem(409, "account_paused", f"@{a.handle} is paused")
    pubs = upsert_publications(db, post, accts, utcnow())
    posts.refresh_status(db, post)
    audit.record(
        db,
        actor,
        "post.publish_now",
        workspace_id=ws.id,
        entity_type="post",
        entity_id=str(post.id),
        after={"accounts": [str(a.id) for a in accts], "dry_run": [p.dry_run for p in pubs]},
    )
    db.commit()
    enqueue([p.id for p in pubs])
    for p in pubs:
        db.refresh(p)
    db.refresh(post)
    return pubs


def enqueue(pub_ids: Iterable[uuid.UUID]) -> None:
    """Hand work to Celery. Failure is harmless: the dispatcher finds due rows in the DB."""
    from app.workers.tasks.publish import publish_task

    for pid in pub_ids:
        try:
            publish_task.apply_async(args=[str(pid)], queue="publish", retry=False)
        except Exception as exc:  # broker down: the dispatcher picks it up on its next tick
            log.warning("publish.enqueue_failed", publication_id=str(pid), error=str(exc))


# --- claiming ------------------------------------------------------------------------------------
def claim(db: Session, pub_id: uuid.UUID, owner: str) -> bool:
    now = utcnow()
    lease = timedelta(seconds=get_settings().publish_lease_seconds)
    due = (
        func.coalesce(Publication.next_attempt_at, Publication.scheduled_at) <= now + DUE_TOLERANCE
    )
    res = db.execute(
        update(Publication)
        .where(
            Publication.id == pub_id,
            or_(
                and_(Publication.state.in_(CLAIMABLE[:3]), due),
                and_(Publication.state == PubState.PUBLISHING, Publication.lease_expires_at < now),
            ),
            or_(Publication.lease_expires_at.is_(None), Publication.lease_expires_at < now),
        )
        .values(
            state=PubState.PUBLISHING,
            lease_owner=owner,
            lease_expires_at=now + lease,
            updated_at=now,
        )
        .execution_options(synchronize_session=False)
    )
    db.commit()
    return int(getattr(res, "rowcount", 0) or 0) == 1


def _release(pub: Publication) -> None:
    pub.lease_owner = None
    pub.lease_expires_at = None


# --- executing -----------------------------------------------------------------------------------
@dataclass
class Outcome:
    publication_id: str
    result: str  # published | retry | deferred | paused | failed | halted | skipped_claim
    detail: str | None = None


def prepare_media(db: Session, pub: Publication) -> None:
    """Make (or reuse) the renditions this publication needs. Runs *before* the lease is taken,
    so a long render can't outlive it; errors resurface inside the publish run itself."""
    if pub.state in TERMINAL_PUB_STATES or (pub.checkpoint or {}).get("remote_id"):
        return
    post = db.get(Post, pub.post_id)
    ws = db.get(Workspace, pub.workspace_id)
    acct = db.get(SocialAccount, pub.social_account_id)
    if not (post and ws and acct):
        return
    variant = posts.variant_for(post, acct.platform, acct.id)
    try:
        renditions.for_platform(db, ws, post, acct.platform, variant.options if variant else {})
        db.commit()
    except Exception as exc:  # reported by the publish run, with retries and alerts
        db.rollback()
        log.info("prepare_media.failed", publication_id=str(pub.id), error=str(exc)[:300])


def execute(pub_id: uuid.UUID | str, owner: str = WORKER_ID) -> Outcome:
    pid = pub_id if isinstance(pub_id, uuid.UUID) else uuid.UUID(str(pub_id))
    with db_session.get_sessionmaker()() as db:
        early = db.get(Publication, pid)
        if early is not None:
            prepare_media(db, early)
        if not claim(db, pid, owner):
            return Outcome(str(pid), "skipped_claim")
        pub = db.get(Publication, pid)
        assert pub is not None
        db.refresh(pub)
        return _run(db, pub, owner)


def _run(db: Session, pub: Publication, owner: str) -> Outcome:
    post = db.get(Post, pub.post_id)
    acct = db.get(SocialAccount, pub.social_account_id)
    ws = db.get(Workspace, pub.workspace_id)
    assert post is not None and acct is not None and ws is not None
    attempt = PublishAttempt(
        publication_id=pub.id,
        attempt_no=(
            db.scalar(
                select(func.count())
                .select_from(PublishAttempt)
                .where(PublishAttempt.publication_id == pub.id)
            )
            or 0
        )
        + 1,
        started_at=utcnow(),
        worker=owner,
        phase_reached=pub.phase,
    )
    db.add(attempt)
    db.commit()
    log_ctx = {"publication_id": str(pub.id), "account_id": str(acct.id), "platform": acct.platform}

    # Safety gates, checked immediately before any outbound call.
    halted = _gate(db, ws, acct)
    if halted:
        state, reason = halted
        pub.state = state
        pub.state_reason = reason
        _release(pub)
        return _finish(
            db,
            pub,
            post,
            attempt,
            "halted" if state == PubState.SCHEDULED else "paused",
            reason,
            log_ctx,
        )

    pub.dry_run = accounts_svc.is_dry_run(acct)
    try:
        adapter, ctx, save, variant = _prepare(db, pub, post, acct, attempt)
        if not pub.dry_run and not pub.checkpoint.get("remote_id"):
            short = quotas.reserve(db, acct.platform, acct.quota_scope_key, pub.id)
            db.commit()
            if short:
                raise RateLimitedError(short.reason, retry_at=short.retry_at, code="quota_used_up")
        if not pub.checkpoint.get("remote_id"):
            pre = adapter.preflight(ctx)
            for w in pre.info.get("warnings", []):
                if w not in (pub.warnings or []):
                    pub.warnings = [*(pub.warnings or []), w]
            if not pre.ok:
                raise RateLimitedError(pre.reason or "preflight deferred", retry_at=pre.retry_at)
        result = adapter.publish(ctx, save)
        pub.remote_id = result.remote_id
        pub.remote_url = result.url
        pub.state = PubState.PUBLISHED
        pub.state_reason = None
        pub.published_at = pub.published_at or utcnow()
        pub.metrics_next_at = pub.metrics_next_at or pub.published_at + timedelta(hours=1)
        pub.last_error_code = None
        pub.last_error_message = None
        pub.needs_followup = True
        if not pub.dry_run:
            quotas.settle(db, pub.id, success=True)
        save("published", {"remote_id": result.remote_id, "url": result.url})
    except PlatformError as exc:
        return _handle_error(db, pub, post, acct, attempt, exc, log_ctx)
    except Exception as exc:  # unknown: treat as transient for a bounded number of attempts
        log.exception("publish.unexpected_error", **log_ctx)
        return _handle_error(
            db,
            pub,
            post,
            acct,
            attempt,
            TransientError(f"unexpected: {exc}", code="unexpected"),
            log_ctx,
        )

    _after_publish(db, pub, acct, adapter, ctx, variant.first_comment if variant else None, save)
    return _finish(db, pub, post, attempt, "published", pub.remote_url, log_ctx)


Saver = Callable[[str, dict[str, Any]], None]
# Platform answers meaning "the project's quota is gone until reset" (not a per-channel cap).
QUOTA_CODES = {"youtube_quotaExceeded", "youtube_dailyLimitExceeded"}


def _prepare(
    db: Session,
    pub: Publication,
    post: Post,
    acct: SocialAccount,
    attempt: PublishAttempt | None,
) -> tuple[Any, PublishContext, Saver, PostVariant | None]:
    """Adapter, context and a checkpoint saver for one run (tokens refreshed if needed)."""
    adapter = registry.get_adapter(acct.platform, dry_run=pub.dry_run)
    variant = posts.variant_for(post, acct.platform, acct.id)
    tokens = accounts_svc.tokens_for(db, acct, adapter)
    ws = db.get(Workspace, pub.workspace_id)
    assert ws is not None
    try:
        prepared = renditions.for_platform(
            db, ws, post, acct.platform, variant.options if variant else {}
        )
    except renditions.RenditionError as exc:
        raise PermanentError(str(exc), code=exc.code) from None
    ctx = PublishContext(
        publication_id=str(pub.id),
        idempotency_key=pub.idempotency_key,
        tokens=tokens,
        account=AccountInfo(
            external_id=acct.external_id,
            handle=acct.handle,
            meta={
                "mode": acct.mode,
                "post_settings": (acct.platform_meta or {}).get("post_settings") or {},
            },
        ),
        media=_media_refs(prepared),
        title=(variant.title if variant else None) or post.title_internal,
        caption=posts.render_caption(variant.caption, variant.hashtags) if variant else "",
        options=dict(variant.options) if variant else {},
        checkpoint=dict(pub.checkpoint or {}),
        dry_run=pub.dry_run,
    )

    def save(phase: str, data: dict[str, Any]) -> None:
        cp = dict(pub.checkpoint or {})
        cp.update(data)
        cp["phase"] = phase
        pub.checkpoint = cp
        pub.phase = phase
        ctx.checkpoint = cp
        if attempt is not None:
            attempt.phase_reached = phase
        pub.lease_expires_at = utcnow() + timedelta(seconds=get_settings().publish_lease_seconds)
        db.commit()

    return adapter, ctx, save, variant


def _gate(db: Session, ws: Workspace, acct: SocialAccount) -> tuple[PubState, str] | None:
    if global_kill_switch(db)["enabled"]:
        return PubState.SCHEDULED, "kill_switch_global"
    if ws.kill_switch:
        return PubState.SCHEDULED, "kill_switch_workspace"
    if acct.status == AccountStatus.NEEDS_REAUTH:
        return PubState.PAUSED, "account_needs_reauth"
    if acct.status == AccountStatus.PAUSED:
        return PubState.PAUSED, "account_paused"
    if acct.status == AccountStatus.DISABLED:
        return PubState.PAUSED, "account_disabled"
    return None


def _media_refs(prepared: list[renditions.Prepared]) -> list[MediaRef]:
    storage = get_storage()
    return [
        MediaRef(
            kind=p.kind,
            path=str(p.path),
            # Instagram and TikTok pull media by URL; a day is enough for their processing.
            url=storage.public_url(p.key, expires_in=24 * 3600),
            size=p.size or p.path.stat().st_size,
            mime=p.mime,
            duration_ms=p.duration_ms,
            width=p.width,
            height=p.height,
        )
        for p in prepared
    ]


def _after_publish(
    db: Session,
    pub: Publication,
    acct: SocialAccount,
    adapter: Any,
    ctx: PublishContext,
    first_comment: str | None,
    save: Any,
) -> None:
    """Verify and post the first comment. Neither undoes a successful publish."""
    assert pub.remote_id
    try:
        v = adapter.verify(ctx, pub.remote_id)
        if v.raw.get("remote_id") and v.raw["remote_id"] != pub.remote_id:
            pub.remote_id = str(v.raw["remote_id"])  # TikTok: public post id after moderation
        if v.url:
            pub.remote_url = v.url
        if v.live:
            pub.verified_at = utcnow()
        if v.raw.get("locked_private"):
            msg = (
                "YouTube made this video private: the Google Cloud project has not passed the "
                "API audit yet (SETUP.md -> YouTube audit)"
            )
            pub.warnings = [*(pub.warnings or []), msg]
            acct.platform_meta = {**(acct.platform_meta or {}), "api_audit": "private_only"}
        save("verified" if v.live else "published", {"verify_status": v.status})
    except PermanentError as exc:
        pub.state = PubState.FAILED
        pub.last_error_code = exc.code
        pub.last_error_message = str(exc)[:2000]
        pub.needs_followup = False
        _release(pub)
        save("rejected", {"verify_status": exc.code})
        return
    except PlatformError as exc:  # verification is retried later by the follow-up runner
        log.warning("publish.verify_failed", publication_id=str(pub.id), error=str(exc))
    wants_comment = bool(first_comment) and adapter.capabilities.first_comment
    cp = pub.checkpoint or {}
    if wants_comment and not cp.get("comment_id") and not cp.get("comment_error"):
        assert first_comment
        try:
            cid = adapter.post_comment(ctx, pub.remote_id, first_comment)
            save("comment_posted", {"comment_id": cid or "none"})
        except PlatformError as exc:
            pub.warnings = [*(pub.warnings or []), f"First comment not posted: {exc}"]
            save(pub.phase or "published", {"comment_error": exc.code or str(exc)[:200]})
    if pub.verified_at is not None:  # comment is done or recorded as failed by now
        pub.needs_followup = False
    _release(pub)
    db.commit()


def _handle_error(
    db: Session,
    pub: Publication,
    post: Post,
    acct: SocialAccount,
    attempt: PublishAttempt,
    exc: PlatformError,
    log_ctx: dict[str, Any],
) -> Outcome:
    db.rollback()  # drop half-applied attribute changes; checkpoints are already committed
    db.refresh(pub)
    db.refresh(acct)
    db.refresh(attempt)
    now = utcnow()
    pub.last_error_code = exc.code or exc.__class__.__name__
    pub.last_error_message = str(exc)[:2000]
    attempt.error_class = exc.__class__.__name__
    attempt.error_code = exc.code
    attempt.error_detail = str(exc)[:2000]
    attempt.http_status = exc.http_status
    attempt.platform_request_id = exc.request_id
    _release(pub)
    if not pub.dry_run and not pub.checkpoint.get("remote_id"):
        quotas.settle(db, pub.id, success=False)
    if isinstance(exc, RateLimitedError) and exc.code in QUOTA_CODES and exc.retry_at:
        quotas.mark_exhausted(db, acct.platform, acct.quota_scope_key, exc.retry_at)
    if isinstance(exc, RateLimitedError):
        pub.state = PubState.DEFERRED
        pub.next_attempt_at = exc.retry_at or now + timedelta(hours=1)
        pub.state_reason = str(exc)[:500]
        result = "deferred"
    elif isinstance(exc, AuthError):
        if not acct.is_demo and acct.status != AccountStatus.NEEDS_REAUTH:
            accounts_svc.mark_needs_reauth(db, acct, str(exc))
        pub.state = PubState.PAUSED
        pub.state_reason = "account_needs_reauth"
        result = "paused"
    elif isinstance(exc, PermanentError):
        pub.state = PubState.FAILED
        pub.state_reason = str(exc)[:500]
        result = "failed"
    else:  # transient / unknown
        pub.attempt_count = (pub.attempt_count or 0) + 1
        if pub.attempt_count >= get_settings().publish_max_attempts:
            pub.state = PubState.FAILED
            pub.state_reason = f"gave up after {pub.attempt_count} attempts: {exc}"[:500]
            result = "failed"
        else:
            pub.state = PubState.RETRY_WAIT
            pub.next_attempt_at = now + backoff(pub.attempt_count)
            pub.state_reason = str(exc)[:500]
            result = "retry"
    return _finish(db, pub, post, attempt, result, str(exc), log_ctx)


def _finish(
    db: Session,
    pub: Publication,
    post: Post,
    attempt: PublishAttempt,
    result: str,
    detail: str | None,
    log_ctx: dict[str, Any],
) -> Outcome:
    attempt.finished_at = utcnow()
    attempt.outcome = result
    attempt.phase_reached = pub.phase
    status_before = post.status
    posts.refresh_status(db, post)
    if result in ("published", "failed", "deferred", "paused"):
        audit.record(
            db,
            audit.Actor.system("publisher"),
            f"publication.{result}",
            workspace_id=pub.workspace_id,
            entity_type="publication",
            entity_id=str(pub.id),
            after={
                "platform": pub.platform,
                "url": pub.remote_url,
                "error": pub.last_error_code,
                "dry_run": pub.dry_run,
                "reason": pub.state_reason,
            },
        )
    if result == "failed":
        _alert_failed(db, pub)
    elif result == "published" and not pub.dry_run:
        _notify_published(db, pub)
    db.commit()
    log.info("publish.outcome", result=result, detail=detail, **log_ctx)
    if post.status != status_before and post.status == PostStatus.FAILED:
        log.warning("post.failed", post_id=str(post.id))
    return Outcome(str(pub.id), result, detail)


def _alert_failed(db: Session, pub: Publication) -> None:
    from app.services import alerts

    ws = db.get(Workspace, pub.workspace_id)
    acct = db.get(SocialAccount, pub.social_account_id)
    if ws is None or acct is None:
        return
    alerts.alert(
        db,
        ws,
        "publication_failed",
        f"A {pub.platform} post failed for @{acct.handle}",
        f"Reason: {pub.state_reason or pub.last_error_message}\n"
        "Fix it and press Retry in Posts (or ask Claude to retry it).",
        dedupe=str(pub.id),
    )


def _notify_published(db: Session, pub: Publication) -> None:
    from app.services import notify

    ws = db.get(Workspace, pub.workspace_id)
    acct = db.get(SocialAccount, pub.social_account_id)
    if ws is None or acct is None:
        return
    notify.fanout(
        db,
        ws,
        "post_published",
        f"Posted to {pub.platform} @{acct.handle}",
        pub.remote_url or "(link appears once the platform finishes processing)",
        {"publication_id": str(pub.id), "post_id": str(pub.post_id), "url": pub.remote_url},
    )


# --- follow-ups: finish verify / first comment after a crash ------------------------------------
FOLLOWUP_DELAY = timedelta(minutes=2)
FOLLOWUP_MAX_TRIES = 10


def followup_ids(db: Session, limit: int = 200) -> list[uuid.UUID]:
    now = utcnow()
    return list(
        db.scalars(
            select(Publication.id)
            .where(
                Publication.needs_followup.is_(True),
                Publication.state == PubState.PUBLISHED,
                or_(Publication.lease_expires_at.is_(None), Publication.lease_expires_at < now),
                Publication.updated_at < now - FOLLOWUP_DELAY,
            )
            .limit(limit)
        )
    )


def run_followup(pub_id: uuid.UUID | str, owner: str = WORKER_ID) -> str:
    pid = pub_id if isinstance(pub_id, uuid.UUID) else uuid.UUID(str(pub_id))
    now = utcnow()
    with db_session.get_sessionmaker()() as db:
        res = db.execute(
            update(Publication)
            .where(
                Publication.id == pid,
                Publication.needs_followup.is_(True),
                Publication.state == PubState.PUBLISHED,
                or_(Publication.lease_expires_at.is_(None), Publication.lease_expires_at < now),
            )
            .values(lease_owner=owner, lease_expires_at=now + timedelta(minutes=10))
            .execution_options(synchronize_session=False)
        )
        db.commit()
        if int(getattr(res, "rowcount", 0) or 0) != 1:
            return "skipped_claim"
        pub = db.get(Publication, pid)
        assert pub is not None
        db.refresh(pub)
        post = db.get(Post, pub.post_id)
        acct = db.get(SocialAccount, pub.social_account_id)
        assert post is not None and acct is not None
        tries = int(pub.checkpoint.get("followup_tries", 0)) + 1
        pub.checkpoint = {**pub.checkpoint, "followup_tries": tries}
        try:
            adapter, ctx, save, variant = _prepare(db, pub, post, acct, None)
        except PlatformError as exc:
            if tries >= FOLLOWUP_MAX_TRIES:
                pub.needs_followup = False
                pub.warnings = [*(pub.warnings or []), f"Could not verify after publishing: {exc}"]
            _release(pub)
            db.commit()
            return "retry"
        _after_publish(
            db, pub, acct, adapter, ctx, variant.first_comment if variant else None, save
        )
        posts.refresh_status(db, post)
        db.commit()
        return "done"


# --- dispatcher (stage 3 extends: missed-slot policy, quotas, batching) --------------------------
def due_ids(db: Session, limit: int = 500) -> list[uuid.UUID]:
    now = utcnow()
    due = func.coalesce(Publication.next_attempt_at, Publication.scheduled_at) <= now
    q = (
        select(Publication.id)
        .join(SocialAccount, SocialAccount.id == Publication.social_account_id)
        .join(Workspace, Workspace.id == Publication.workspace_id)
        .where(
            or_(
                and_(Publication.state.in_(CLAIMABLE[:3]), due),
                and_(Publication.state == PubState.PUBLISHING, Publication.lease_expires_at < now),
            ),
            SocialAccount.status == AccountStatus.ACTIVE,
            Workspace.kill_switch.is_(False),
        )
        .order_by(func.coalesce(Publication.next_attempt_at, Publication.scheduled_at))
        .limit(limit)
    )
    return list(db.scalars(q))


def dispatch_once(limit: int = 500) -> int:
    from app.services import scheduling

    with db_session.get_sessionmaker()() as db:
        if scheduling.handle_missed_slots(db):
            db.commit()
        followups = followup_ids(db)
        if global_kill_switch(db)["enabled"]:
            ids: list[uuid.UUID] = []
        else:
            ids = due_ids(db, limit)
    enqueue(ids)
    enqueue_followups(followups)
    return len(ids)


def enqueue_followups(pub_ids: Iterable[uuid.UUID]) -> None:
    from app.workers.tasks.publish import followup_task

    for pid in pub_ids:
        try:
            followup_task.apply_async(args=[str(pid)], queue="publish", retry=False)
        except Exception as exc:
            log.warning("publish.followup_enqueue_failed", publication_id=str(pid), error=str(exc))


# --- user actions --------------------------------------------------------------------------------
ACTIONS = ("cancel", "pause", "resume", "retry", "skip")


def change_publication(
    db: Session, pub: Publication, action: str, actor: audit.Actor
) -> Publication:
    before = pub.state
    if action not in ACTIONS:
        raise Problem(422, "unknown_action", f"Unknown action '{action}'", allowed=list(ACTIONS))
    if pub.state == PubState.PUBLISHING:
        raise Problem(409, "publication_in_flight", "It is publishing right now; try again shortly")
    now = utcnow()
    if action in ("cancel", "skip"):
        if pub.state not in ACTIVE_PUB_STATES:
            raise Problem(409, "not_active", f"Can't {action} a {pub.state} publication")
        pub.state = PubState.CANCELED if action == "cancel" else PubState.SKIPPED
        pub.state_reason = f"{action} by {actor.label or actor.type}"
    elif action == "pause":
        if pub.state not in ACTIVE_PUB_STATES:
            raise Problem(409, "not_active", f"Can't pause a {pub.state} publication")
        pub.state = PubState.PAUSED
        pub.state_reason = "paused_by_user"
    elif action == "resume":
        if pub.state != PubState.PAUSED:
            raise Problem(409, "not_paused", "Only paused publications can be resumed")
        pub.state = PubState.SCHEDULED
        pub.state_reason = None
        pub.next_attempt_at = max(pub.scheduled_at, now)
    elif action == "retry":
        if pub.state not in (PubState.FAILED, PubState.RETRY_WAIT, PubState.DEFERRED):
            raise Problem(409, "not_retryable", f"Can't retry a {pub.state} publication")
        pub.state = PubState.SCHEDULED
        pub.state_reason = None
        pub.attempt_count = 0
        pub.next_attempt_at = now  # keeps the checkpoint, so it reconciles instead of re-posting
    post = db.get(Post, pub.post_id)
    assert post is not None
    posts.refresh_status(db, post)
    audit.record(
        db,
        actor,
        f"publication.{action}",
        workspace_id=pub.workspace_id,
        entity_type="publication",
        entity_id=str(pub.id),
        before={"state": before},
        after={"state": pub.state},
    )
    db.commit()
    if action == "retry":
        enqueue([pub.id])
    return pub


def get_publication(db: Session, ws_id: uuid.UUID, pub_id: uuid.UUID | str) -> Publication:
    try:
        pid = pub_id if isinstance(pub_id, uuid.UUID) else uuid.UUID(str(pub_id))
    except ValueError:
        raise Problem(404, "not_found", "Publication not found") from None
    pub = db.get(Publication, pid)
    if not pub or pub.workspace_id != ws_id:
        raise Problem(404, "not_found", "Publication not found")
    return pub
