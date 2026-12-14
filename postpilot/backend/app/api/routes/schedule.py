"""Queues, scheduling (preview -> commit), calendar feed, coverage, batch undo, dead letter."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, Header, Query, Response
from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from app.api.content_schemas import PublicationOut
from app.api.deps import WorkspaceContext, require
from app.api.schedule_schemas import (
    AssignmentOut,
    CalendarItem,
    CalendarOut,
    DayCountOut,
    QueueIn,
    QueueItemOut,
    QueueOut,
    QueuePatch,
    ReorderIn,
    ReschedulePatch,
    RunwayOut,
    ScheduleIn,
    ScheduleOut,
    SkipOut,
)
from app.core.errors import Problem
from app.core.timeutil import ensure_utc
from app.db.models import (
    Post,
    Publication,
    PubState,
    Queue,
    QueueItem,
    QueueSlot,
    SocialAccount,
)
from app.db.session import get_db
from app.domain import slots as sl
from app.permissions import Perm
from app.services import audit, posts, publisher, quotas, scheduling

router = APIRouter(tags=["schedule"])


def _queue_out(db: Session, ctx: WorkspaceContext, q: Queue) -> QueueOut:
    n = db.scalar(select(func.count()).select_from(QueueItem).where(QueueItem.queue_id == q.id))
    return QueueOut.of(
        q, str(scheduling.queue_tz(ctx.workspace, q)), scheduling.queue_accounts(db, q), n or 0
    )


def _label(post: Post) -> str:
    if post.title_internal:  # the common case: no relationship loads at all
        return post.title_internal
    yt = next((v for v in post.variants if v.platform == "youtube"), None)
    first = post.variants[0] if post.variants else None
    return (
        (yt.title if yt else None)
        or (first.caption[:60] if first and first.caption else None)
        or (post.media[0].asset.filename if post.media else None)
        or "Untitled"
    )


# --- queues --------------------------------------------------------------------------------------
@router.get("/queues", response_model=list[QueueOut])
def list_queues(
    ctx: WorkspaceContext = Depends(require(Perm.CONTENT_READ)), db: Session = Depends(get_db)
) -> list[QueueOut]:
    qs = scheduling.list_queues(db, ctx.workspace)
    db.commit()
    return [_queue_out(db, ctx, q) for q in qs]


@router.post("/queues", response_model=QueueOut, status_code=201)
def create_queue(
    body: QueueIn,
    ctx: WorkspaceContext = Depends(require(Perm.SCHEDULE_WRITE)),
    db: Session = Depends(get_db),
) -> QueueOut:
    if db.scalar(
        select(Queue.id).where(Queue.workspace_id == ctx.workspace.id, Queue.name == body.name)
    ):
        raise Problem(409, "queue_exists", f"A queue named '{body.name}' already exists")
    q = Queue(workspace_id=ctx.workspace.id, name=body.name, offsets={})
    db.add(q)
    db.flush()
    slots = [(s.weekday, s.time) for s in body.slots] if body.slots else sl.default_template()
    for wd, t in slots:
        db.add(QueueSlot(queue_id=q.id, weekday=wd, local_time=sl.parse_hhmm(t).strftime("%H:%M")))
    db.flush()
    db.refresh(q)
    scheduling.update_queue(
        db,
        ctx.workspace,
        q,
        ctx.actor,
        timezone=body.timezone,
        offsets=body.offsets or dict(sl.DEFAULT_OFFSETS),
        accounts=list(body.account_ids),
    )
    db.commit()
    return _queue_out(db, ctx, q)


@router.get("/queues/{queue_id}", response_model=QueueOut)
def get_queue(
    queue_id: str,
    ctx: WorkspaceContext = Depends(require(Perm.CONTENT_READ)),
    db: Session = Depends(get_db),
) -> QueueOut:
    return _queue_out(db, ctx, scheduling.get_queue(db, ctx.workspace, queue_id))


@router.patch("/queues/{queue_id}", response_model=QueueOut)
def patch_queue(
    queue_id: str,
    body: QueuePatch,
    ctx: WorkspaceContext = Depends(require(Perm.SCHEDULE_WRITE)),
    db: Session = Depends(get_db),
) -> QueueOut:
    q = scheduling.get_queue(db, ctx.workspace, queue_id)
    scheduling.update_queue(
        db,
        ctx.workspace,
        q,
        ctx.actor,
        name=body.name,
        timezone=body.timezone,
        paused=body.paused,
        offsets=body.offsets,
        slots=[(s.weekday, s.time) for s in body.slots] if body.slots is not None else None,
        accounts=list(body.account_ids) if body.account_ids is not None else None,
    )
    db.commit()
    return _queue_out(db, ctx, q)


@router.delete("/queues/{queue_id}", status_code=204)
def delete_queue(
    queue_id: str,
    ctx: WorkspaceContext = Depends(require(Perm.SCHEDULE_WRITE)),
    db: Session = Depends(get_db),
) -> Response:
    q = scheduling.get_queue(db, ctx.workspace, queue_id)
    if q.is_default:
        raise Problem(409, "default_queue", "The default queue can't be deleted")
    item_ids = list(db.scalars(select(QueueItem.id).where(QueueItem.queue_id == q.id)))
    for pub in db.scalars(select(Publication).where(Publication.queue_item_id.in_(item_ids))):
        pub.queue_item_id = None  # they keep their times
    audit.record(
        db,
        ctx.actor,
        "queue.deleted",
        workspace_id=ctx.workspace.id,
        entity_type="queue",
        entity_id=str(q.id),
        before={"name": q.name},
    )
    db.delete(q)
    db.commit()
    return Response(status_code=204)


@router.get("/queues/{queue_id}/items", response_model=list[QueueItemOut])
def queue_items(
    queue_id: str,
    ctx: WorkspaceContext = Depends(require(Perm.CONTENT_READ)),
    db: Session = Depends(get_db),
) -> list[QueueItemOut]:
    q = scheduling.get_queue(db, ctx.workspace, queue_id)
    out = []
    for item in db.scalars(
        select(QueueItem).where(QueueItem.queue_id == q.id).order_by(QueueItem.position)
    ):
        post = db.get(Post, item.post_id)
        if post is None:
            continue
        pubs = list(db.scalars(select(Publication).where(Publication.queue_item_id == item.id)))
        upcoming = [p.scheduled_at for p in pubs if p.state == PubState.SCHEDULED]
        out.append(
            QueueItemOut(
                post_id=post.id,
                position=item.position,
                label=_label(post),
                kind=post.kind,
                next_at=min(upcoming) if upcoming else None,
                states={p.platform: p.state for p in pubs},
            )
        )
    return out


@router.post("/queues/{queue_id}/reorder", response_model=list[QueueItemOut])
def reorder_queue(
    queue_id: str,
    body: ReorderIn,
    ctx: WorkspaceContext = Depends(require(Perm.SCHEDULE_WRITE)),
    db: Session = Depends(get_db),
) -> list[QueueItemOut]:
    q = scheduling.get_queue(db, ctx.workspace, queue_id)
    scheduling.reorder(db, ctx.workspace, q, list(body.post_ids), ctx.actor)
    db.commit()
    return queue_items(queue_id, ctx, db)


@router.delete("/queues/{queue_id}/items/{post_id}", status_code=204)
def remove_from_queue(
    queue_id: str,
    post_id: uuid.UUID,
    ctx: WorkspaceContext = Depends(require(Perm.SCHEDULE_WRITE)),
    db: Session = Depends(get_db),
) -> Response:
    q = scheduling.get_queue(db, ctx.workspace, queue_id)
    item = db.scalar(
        select(QueueItem).where(QueueItem.queue_id == q.id, QueueItem.post_id == post_id)
    )
    if item is None:
        raise Problem(404, "not_found", "That post isn't in this queue")
    for pub in db.scalars(select(Publication).where(Publication.queue_item_id == item.id)):
        if pub.state == PubState.SCHEDULED:
            publisher.change_publication(db, pub, "cancel", ctx.actor)
        pub.queue_item_id = None
    db.delete(item)
    db.flush()
    scheduling.recompute_queue(db, ctx.workspace, q)
    post = db.get(Post, post_id)
    if post is not None:
        posts.refresh_status(db, post)
    db.commit()
    return Response(status_code=204)


@router.get("/runway", response_model=list[RunwayOut])
def runway(
    ctx: WorkspaceContext = Depends(require(Perm.CONTENT_READ)), db: Session = Depends(get_db)
) -> list[RunwayOut]:
    out = []
    for a in scheduling.active_accounts(db, ctx.workspace):
        r = scheduling.runway(db, ctx.workspace, a)
        out.append(RunwayOut(account_id=a.id, platform=a.platform, handle=a.handle, **r))
    return out


# --- scheduling ----------------------------------------------------------------------------------
def build_plan(db: Session, ctx: WorkspaceContext, body: ScheduleIn) -> scheduling.Plan:
    post_list = [posts.get_post(db, ctx.workspace.id, pid) for pid in dict.fromkeys(body.post_ids)]
    accts: list[SocialAccount] | None = None
    if body.account_ids:
        accts = []
        for aid in dict.fromkeys(body.account_ids):
            a = db.get(SocialAccount, aid)
            if a is None or a.workspace_id != ctx.workspace.id:
                raise Problem(404, "not_found", f"Account '{aid}' not found")
            accts.append(a)
    if body.mode == "queue":
        q = scheduling.get_queue(db, ctx.workspace, body.queue)
        return scheduling.plan_queue(db, ctx.workspace, post_list, q, accts)
    if accts is None:
        accts = scheduling.active_accounts(db, ctx.workspace)
    if body.mode == "at":
        if body.at is None:
            raise Problem(422, "at_required", "Give `at` for mode=at")
        return scheduling.plan_at(db, ctx.workspace, post_list, accts, body.at)
    if body.start is None or body.end is None:
        raise Problem(422, "range_required", "Give `start` and `end` for mode=spread")
    return scheduling.plan_spread(
        db, ctx.workspace, post_list, accts, body.start, body.end, body.min_gap_minutes
    )


def plan_out(plan: scheduling.Plan, preview: bool, batch_id: str | None) -> ScheduleOut:
    return ScheduleOut(
        preview=preview,
        mode=plan.mode,
        batch_id=batch_id,
        assignments=[
            AssignmentOut(post_id=x.post_id, account_id=x.account_id, platform=x.platform, at=x.at)
            for x in sorted(plan.assignments, key=lambda x: (x.at, x.platform))
        ],
        skipped=[SkipOut(**s) for s in plan.skipped],
        warnings=plan.warnings,
    )


@router.post("/schedule", response_model=ScheduleOut)
def schedule(
    body: ScheduleIn,
    ctx: WorkspaceContext = Depends(require(Perm.SCHEDULE_WRITE)),
    db: Session = Depends(get_db),
) -> ScheduleOut:
    plan = build_plan(db, ctx, body)
    if body.preview:
        db.rollback()
        return plan_out(plan, True, None)
    batch_id = scheduling.new_batch_id()
    scheduling.commit(db, ctx.workspace, plan, ctx.actor, batch_id=batch_id)
    db.commit()
    return plan_out(plan, False, batch_id if plan.assignments else None)


@router.patch("/publications/{pub_id}", response_model=PublicationOut)
def reschedule(
    pub_id: uuid.UUID,
    body: ReschedulePatch,
    response: Response,
    if_match: str | None = Header(default=None),
    ctx: WorkspaceContext = Depends(require(Perm.SCHEDULE_WRITE)),
    db: Session = Depends(get_db),
) -> Publication:
    pub = publisher.get_publication(db, ctx.workspace.id, pub_id)
    scheduling.reschedule(db, ctx.workspace, pub, body.scheduled_at, ctx.actor, if_match=if_match)
    db.commit()
    db.refresh(pub)
    response.headers["ETag"] = scheduling.etag(pub)
    return pub


@router.post("/batches/{batch_id}/undo")
def undo_batch(
    batch_id: str,
    ctx: WorkspaceContext = Depends(require(Perm.SCHEDULE_WRITE)),
    db: Session = Depends(get_db),
) -> dict[str, int]:
    res = scheduling.undo_batch(db, ctx.workspace, batch_id, ctx.actor)
    db.commit()
    return res


@router.get("/publications/dead-letter", response_model=list[PublicationOut])
def dead_letter(
    limit: int = Query(default=100, ge=1, le=500),
    ctx: WorkspaceContext = Depends(require(Perm.CONTENT_READ)),
    db: Session = Depends(get_db),
) -> list[Publication]:
    return list(
        db.scalars(
            select(Publication)
            .where(
                Publication.workspace_id == ctx.workspace.id,
                Publication.state == PubState.FAILED,
            )
            .order_by(Publication.updated_at.desc())
            .limit(limit)
        )
    )


# --- calendar and coverage -----------------------------------------------------------------------
@router.get("/calendar", response_model=CalendarOut)
def calendar(
    start: datetime = Query(alias="from"),
    end: datetime = Query(alias="to"),
    account_id: uuid.UUID | None = None,
    ctx: WorkspaceContext = Depends(require(Perm.CONTENT_READ)),
    db: Session = Depends(get_db),
) -> CalendarOut:
    start, end = ensure_utc(start), ensure_utc(end)
    if end <= start or end - start > timedelta(days=62):
        raise Problem(422, "bad_range", "The range must be positive and at most 62 days")
    # Columns only: full ORM rows would decode JSON and decrypt account tokens per item.
    q = (
        select(
            Publication.id,
            Publication.post_id,
            Publication.social_account_id,
            Publication.platform,
            Publication.scheduled_at,
            Publication.state,
            Publication.dry_run,
            Publication.remote_url,
            Publication.updated_at,
            Publication.queue_item_id,
            SocialAccount.handle,
            Post.kind,
            Post.title_internal,
        )
        .join(SocialAccount, SocialAccount.id == Publication.social_account_id)
        .join(Post, Post.id == Publication.post_id)
        .where(
            Publication.workspace_id == ctx.workspace.id,
            Publication.scheduled_at >= start,
            Publication.scheduled_at < end,
            Publication.state.not_in([PubState.CANCELED]),
        )
        .order_by(Publication.scheduled_at)
    )
    if account_id:
        q = q.where(Publication.social_account_id == account_id)
    rows = db.execute(q).all()
    untitled = {r.post_id for r in rows if not r.title_internal}
    labels: dict[uuid.UUID, str] = {}
    if untitled:  # rare: posts without an internal title get one from their text or file
        for post in db.scalars(
            select(Post).where(Post.id.in_(untitled)).options(selectinload(Post.variants))
        ):
            labels[post.id] = _label(post)
    items = [
        CalendarItem(
            id=r.id,
            post_id=r.post_id,
            account_id=r.social_account_id,
            platform=r.platform,
            handle=r.handle,
            at=r.scheduled_at,
            state=r.state,
            label=r.title_internal or labels.get(r.post_id, "Untitled"),
            kind=r.kind,
            dry_run=r.dry_run,
            url=r.remote_url,
            etag=scheduling.etag_at(r.updated_at),
            queued=r.queue_item_id is not None,
        )
        for r in rows
    ]
    tz = scheduling.ws_tz(ctx.workspace)
    first = start.astimezone(tz).date()
    ndays = (end.astimezone(tz).date() - first).days + 1
    days = [
        DayCountOut(**{**d.__dict__, "short": d.short})
        for d in scheduling.coverage(db, ctx.workspace, start_day=first, days=ndays)
    ]
    return CalendarOut(timezone=str(tz), items=items, days=days)


@router.get("/coverage", response_model=list[DayCountOut])
def coverage(
    days: int = Query(default=7, ge=1, le=62),
    ctx: WorkspaceContext = Depends(require(Perm.CONTENT_READ)),
    db: Session = Depends(get_db),
) -> list[DayCountOut]:
    return [
        DayCountOut(**{**d.__dict__, "short": d.short})
        for d in scheduling.coverage(db, ctx.workspace, days=days)
    ]


@router.post("/coverage/fill")
def fill_coverage(
    ctx: WorkspaceContext = Depends(require(Perm.SCHEDULE_WRITE)),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    res = scheduling.fill_short_days(db, ctx.workspace, ctx.actor)
    db.commit()
    return {"filled": res["filled"], "batch_id": res["batch"], "short": len(res["short"])}


@router.get("/quotas")
def quota_usage(
    ctx: WorkspaceContext = Depends(require(Perm.CONTENT_READ)), db: Session = Depends(get_db)
) -> dict[str, object]:
    out: dict[str, object] = {}
    for a in scheduling.active_accounts(db, ctx.workspace):
        if a.quota_scope_key and not a.is_demo and a.platform == "youtube":
            out[a.quota_scope_key] = quotas.usage(db, a.quota_scope_key, a.platform)
    db.commit()
    return {"as_of": datetime.now(UTC).isoformat(), "buckets": out}
