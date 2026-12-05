"""Scheduling: queues and slots, exact times, bulk spread, preview-then-commit, batch undo,
the daily-minimum coverage check, runway, and the missed-slot policy.

Every write path plans first (pure, no side effects) and then commits the plan in one transaction,
so `preview=True` shows exactly what would happen.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.errors import Problem
from app.core.logging import get_logger
from app.core.timeutil import ensure_utc, utcnow
from app.db.models import (
    ACTIVE_PUB_STATES,
    AccountStatus,
    Post,
    Publication,
    PubState,
    Queue,
    QueueItem,
    QueueSlot,
    QueueTarget,
    SocialAccount,
    Workspace,
)
from app.domain import slots as sl
from app.services import audit, evergreen, posts

log = get_logger(__name__)

LEAD = timedelta(minutes=2)  # never plan a slot closer than this to now
HORIZON_DAYS = 730
# States that occupy a slot / count toward a day's total.
OCCUPYING = (*ACTIVE_PUB_STATES, PubState.PUBLISHED)
MOVABLE = (PubState.SCHEDULED,)


def _minute(dt: datetime) -> datetime:
    return ensure_utc(dt).replace(second=0, microsecond=0)


def ws_tz(ws: Workspace) -> ZoneInfo:
    return ZoneInfo(ws.timezone or get_settings().default_timezone)


def acct_tz(ws: Workspace, acct: SocialAccount) -> ZoneInfo:
    return ZoneInfo(acct.timezone) if acct.timezone else ws_tz(ws)


def queue_tz(ws: Workspace, q: Queue) -> ZoneInfo:
    return ZoneInfo(q.timezone) if q.timezone else ws_tz(ws)


# --- queues --------------------------------------------------------------------------------------
def ensure_default_queue(db: Session, ws: Workspace) -> Queue:
    q = db.scalar(select(Queue).where(Queue.workspace_id == ws.id, Queue.is_default.is_(True)))
    if q is not None:
        return q
    q = Queue(workspace_id=ws.id, name="Default", is_default=True, offsets=dict(sl.DEFAULT_OFFSETS))
    db.add(q)
    db.flush()
    for wd, t in sl.default_template():
        db.add(QueueSlot(queue_id=q.id, weekday=wd, local_time=t))
    # Accounts connected before queues existed (upgrades) join it too.
    for aid in db.scalars(
        select(SocialAccount.id).where(
            SocialAccount.workspace_id == ws.id, SocialAccount.status != AccountStatus.DISABLED
        )
    ):
        db.add(QueueTarget(queue_id=q.id, social_account_id=aid))
    db.flush()
    db.refresh(q)
    return q


def attach_account(db: Session, ws: Workspace, acct: SocialAccount) -> None:
    """New accounts join the default queue, so they get 3 slots a day straight away."""
    q = ensure_default_queue(db, ws)
    exists = db.scalar(
        select(QueueTarget.id).where(
            QueueTarget.queue_id == q.id, QueueTarget.social_account_id == acct.id
        )
    )
    if not exists:
        db.add(QueueTarget(queue_id=q.id, social_account_id=acct.id))
        db.flush()


def list_queues(db: Session, ws: Workspace) -> list[Queue]:
    ensure_default_queue(db, ws)
    return list(
        db.scalars(
            select(Queue)
            .where(Queue.workspace_id == ws.id)
            .order_by(Queue.is_default.desc(), Queue.name)
        )
    )


def get_queue(db: Session, ws: Workspace, ref: str | uuid.UUID | None) -> Queue:
    if ref is None or ref == "" or ref == "default":
        return ensure_default_queue(db, ws)
    q: Queue | None = None
    try:
        q = db.get(Queue, uuid.UUID(str(ref)))
    except ValueError:
        q = db.scalar(select(Queue).where(Queue.workspace_id == ws.id, Queue.name == str(ref)))
    if q is None or q.workspace_id != ws.id:
        raise Problem(404, "queue_not_found", f"Queue '{ref}' not found")
    return q


def queue_accounts(db: Session, q: Queue) -> list[SocialAccount]:
    return list(
        db.scalars(
            select(SocialAccount)
            .join(QueueTarget, QueueTarget.social_account_id == SocialAccount.id)
            .where(QueueTarget.queue_id == q.id)
            .order_by(SocialAccount.platform, SocialAccount.handle)
        )
    )


def queues_for_account(db: Session, acct: SocialAccount) -> list[Queue]:
    return list(
        db.scalars(
            select(Queue)
            .join(QueueTarget, QueueTarget.queue_id == Queue.id)
            .where(QueueTarget.social_account_id == acct.id)
            .order_by(Queue.is_default.desc(), Queue.name)
        )
    )


def template(q: Queue) -> list[tuple[int, str]]:
    return [(s.weekday, s.local_time) for s in q.slots]


def offset_for(q: Queue, acct: SocialAccount) -> int:
    offs = q.offsets or {}
    return int(offs.get(str(acct.id), offs.get(acct.platform, 0)))


def update_queue(
    db: Session,
    ws: Workspace,
    q: Queue,
    actor: audit.Actor,
    *,
    name: str | None = None,
    timezone: str | None = None,
    paused: bool | None = None,
    offsets: dict[str, int] | None = None,
    slots: list[tuple[int, str]] | None = None,
    accounts: list[uuid.UUID] | None = None,
) -> Queue:
    before = {
        "slots": template(q),
        "offsets": q.offsets,
        "paused": q.paused,
        "timezone": q.timezone,
        "name": q.name,
    }
    if name is not None:
        q.name = name
    if timezone is not None:
        try:
            ZoneInfo(timezone)
        except Exception as exc:
            raise Problem(422, "bad_timezone", f"Unknown time zone '{timezone}'") from exc
        q.timezone = timezone or None
    if paused is not None:
        q.paused = paused
    if offsets is not None:
        q.offsets = {str(k): int(v) for k, v in offsets.items()}
    if slots is not None:
        clean = sorted({(int(wd), sl.parse_hhmm(t).strftime("%H:%M")) for wd, t in slots})
        if any(not 0 <= wd <= 6 for wd, _ in clean):
            raise Problem(422, "bad_weekday", "weekday must be 0 (Monday) .. 6 (Sunday)")
        q.slots.clear()
        db.flush()
        for wd, t in clean:
            q.slots.append(QueueSlot(weekday=wd, local_time=t))
    if accounts is not None:
        q.targets.clear()
        db.flush()
        for aid in dict.fromkeys(accounts):
            a = db.get(SocialAccount, aid)
            if a is None or a.workspace_id != ws.id:
                raise Problem(404, "not_found", f"Account '{aid}' not found")
            q.targets.append(QueueTarget(social_account_id=a.id))
    db.flush()
    db.refresh(q)
    moved = recompute_queue(db, ws, q)
    audit.record(
        db,
        actor,
        "queue.updated",
        workspace_id=ws.id,
        entity_type="queue",
        entity_id=str(q.id),
        before=before,
        after={
            "slots": template(q),
            "offsets": q.offsets,
            "paused": q.paused,
            "timezone": q.timezone,
            "name": q.name,
            "moved": moved,
        },
    )
    return q


# --- occupancy and slot streams ------------------------------------------------------------------
def occupied(
    db: Session, account_ids: Iterable[uuid.UUID], start: datetime, end: datetime
) -> dict[uuid.UUID, set[datetime]]:
    out: dict[uuid.UUID, set[datetime]] = defaultdict(set)
    ids = list(account_ids)
    if not ids:
        return out
    for aid, at in db.execute(
        select(Publication.social_account_id, Publication.scheduled_at).where(
            Publication.social_account_id.in_(ids),
            Publication.state.in_(OCCUPYING),
            Publication.scheduled_at >= start,
            Publication.scheduled_at < end,
        )
    ):
        out[aid].add(_minute(at))
    return out


def slot_stream(q: Queue, tz: ZoneInfo, acct: SocialAccount, after: datetime) -> Iterator[sl.Slot]:
    tpl = template(q)
    if not tpl:
        return
    off = offset_for(q, acct)
    start = after
    limit = after + timedelta(days=HORIZON_DAYS)
    while start < limit:
        end = start + timedelta(days=28)
        yield from sl.iter_slots(tpl, tz, start, end, off)
        start = end


# --- planning ------------------------------------------------------------------------------------
@dataclass
class Assignment:
    post_id: uuid.UUID
    account_id: uuid.UUID
    platform: str
    at: datetime
    queue_id: uuid.UUID | None = None
    generation: int = 0
    recycled_from: uuid.UUID | None = None


@dataclass
class Plan:
    mode: str
    assignments: list[Assignment] = field(default_factory=list)
    skipped: list[dict[str, str]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def compatible(post: Post, acct: SocialAccount) -> str | None:
    """None if the post can go to this account, else why not."""
    if acct.status == AccountStatus.DISABLED:
        return "account disconnected"
    from app.services.renditions import check  # media rules (a carousel becomes a YouTube video)

    blocking = [i.message for i in check(post, acct.platform) if not i.fixable]
    if blocking:
        return "; ".join(blocking)
    platforms = {v.platform for v in post.variants}
    if platforms and acct.platform not in platforms:
        return f"no {acct.platform} text on this post"
    return None


def _existing(db: Session, post_ids: list[uuid.UUID]) -> dict[tuple[uuid.UUID, uuid.UUID], str]:
    return {
        (p, a): s
        for p, a, s in db.execute(
            select(Publication.post_id, Publication.social_account_id, Publication.state).where(
                Publication.post_id.in_(post_ids), Publication.generation == 0
            )
        )
    }


def _check_post(post: Post) -> None:
    if not post.approved_at:
        raise Problem(
            409,
            "post_not_approved",
            f"Post {str(post.id)[-10:]} needs approval before it can be scheduled",
            hint="Approve it first (approval is on for this workspace).",
        )


def _pairs(
    db: Session,
    plan: Plan,
    post_list: list[Post],
    acct_list: list[SocialAccount],
) -> Iterator[tuple[Post, SocialAccount]]:
    existing = _existing(db, [p.id for p in post_list])
    for post in post_list:
        _check_post(post)
        for acct in acct_list:
            why = compatible(post, acct)
            state = existing.get((post.id, acct.id))
            if (
                why is None
                and state is not None
                and state
                not in (
                    PubState.CANCELED,
                    PubState.SKIPPED,
                    PubState.FAILED,
                )
            ):
                why = f"already {state} (use reschedule)"
            if why:
                plan.skipped.append({"post": str(post.id), "account": str(acct.id), "why": why})
                continue
            yield post, acct


def plan_queue(
    db: Session,
    ws: Workspace,
    post_list: list[Post],
    q: Queue,
    accounts: list[SocialAccount] | None = None,
    *,
    after: datetime | None = None,
) -> Plan:
    """Each post takes the next open slot on every target account, in order."""
    plan = Plan(mode="queue")
    targets = accounts if accounts is not None else queue_accounts(db, q)
    targets = [a for a in targets if a.status != AccountStatus.DISABLED]
    if not targets:
        raise Problem(
            422,
            "queue_has_no_accounts",
            f"Queue '{q.name}' has no accounts",
            hint="Add accounts to the queue (set_queue) or pass accounts=[...].",
        )
    if not q.slots:
        raise Problem(422, "queue_has_no_slots", f"Queue '{q.name}' has no time slots")
    tz = queue_tz(ws, q)
    start = max(after or utcnow(), utcnow()) + LEAD
    taken = occupied(db, [a.id for a in targets], start, start + timedelta(days=HORIZON_DAYS))
    streams = {a.id: slot_stream(q, tz, a, start) for a in targets}
    for post, acct in _pairs(db, plan, post_list, targets):
        for slot in streams[acct.id]:
            at = _minute(slot.at)
            if at not in taken[acct.id]:
                taken[acct.id].add(at)
                plan.assignments.append(Assignment(post.id, acct.id, acct.platform, at, q.id))
                break
        else:
            plan.skipped.append(
                {"post": str(post.id), "account": str(acct.id), "why": "no free slot in 2 years"}
            )
    _frequency_warnings(db, ws, plan)
    return plan


def plan_at(
    db: Session,
    ws: Workspace,
    post_list: list[Post],
    accounts: list[SocialAccount],
    at: datetime,
) -> Plan:
    plan = Plan(mode="at")
    at = ensure_utc(at)
    if at < utcnow() - timedelta(minutes=1):
        raise Problem(422, "time_in_past", "That time is in the past", hint="Use post_now instead.")
    for post, acct in _pairs(db, plan, post_list, accounts):
        plan.assignments.append(Assignment(post.id, acct.id, acct.platform, _minute(at)))
    _frequency_warnings(db, ws, plan)
    return plan


def plan_spread(
    db: Session,
    ws: Workspace,
    post_list: list[Post],
    accounts: list[SocialAccount],
    start: datetime,
    end: datetime,
    min_gap_minutes: int = 60,
) -> Plan:
    """Spread the posts evenly over [start, end) per account, at least min_gap apart."""
    plan = Plan(mode="spread")
    start = max(ensure_utc(start), utcnow() + LEAD)
    end = ensure_utc(end)
    if end <= start:
        raise Problem(422, "bad_range", "The end must be after the start (and in the future)")
    per_acct: dict[uuid.UUID, list[Post]] = defaultdict(list)
    by_id = {a.id: a for a in accounts}
    for post, acct in _pairs(db, plan, post_list, accounts):
        per_acct[acct.id].append(post)
    taken = occupied(db, list(per_acct), start, end + timedelta(days=1))
    for aid, plist in per_acct.items():
        times = sl.spread(start, end, len(plist), timedelta(minutes=min_gap_minutes))
        for i, post in enumerate(plist):
            if i >= len(times):
                plan.skipped.append(
                    {"post": str(post.id), "account": str(aid), "why": "doesn't fit the range"}
                )
                continue
            at = _minute(times[i])
            while at in taken[aid]:
                at += timedelta(minutes=1)
            taken[aid].add(at)
            plan.assignments.append(Assignment(post.id, aid, by_id[aid].platform, at))
    _frequency_warnings(db, ws, plan)
    return plan


def _frequency_warnings(db: Session, ws: Workspace, plan: Plan) -> None:
    """Warn (never block) when an account-day would go above its warn_above."""
    if not plan.assignments:
        return
    accts = {
        a.id: a
        for a in db.scalars(
            select(SocialAccount).where(
                SocialAccount.id.in_({x.account_id for x in plan.assignments})
            )
        )
    }
    new: dict[tuple[uuid.UUID, date], int] = defaultdict(int)
    for x in plan.assignments:
        new[(x.account_id, sl.local_day(x.at, acct_tz(ws, accts[x.account_id])))] += 1
    for (aid, day), n in sorted(new.items(), key=lambda kv: (kv[0][1], str(kv[0][0]))):
        a = accts[aid]
        tz = acct_tz(ws, a)
        lo, hi = sl.day_bounds(day, tz)
        have = (
            db.scalar(
                select(func.count())
                .select_from(Publication)
                .where(
                    Publication.social_account_id == aid,
                    Publication.state.in_(OCCUPYING),
                    Publication.scheduled_at >= lo,
                    Publication.scheduled_at < hi,
                )
            )
            or 0
        )
        if have + n > a.warn_above:
            plan.warnings.append(
                f"{day:%a %b %d}: {a.platform} @{a.handle} would have {have + n} posts "
                f"(above {a.warn_above}/day; allowed, but heavy)"
            )


# --- committing ----------------------------------------------------------------------------------
def commit(
    db: Session,
    ws: Workspace,
    plan: Plan,
    actor: audit.Actor,
    *,
    batch_id: str | None = None,
) -> list[Publication]:
    from app.services.publisher import upsert_publications

    batch_id = batch_id or new_batch_id()
    post_cache: dict[uuid.UUID, Post] = {}
    acct_cache: dict[uuid.UUID, SocialAccount] = {}
    items: dict[tuple[uuid.UUID, uuid.UUID], QueueItem] = {}
    out: list[Publication] = []
    for x in plan.assignments:
        post = post_cache.get(x.post_id) or db.get(Post, x.post_id)
        acct = acct_cache.get(x.account_id) or db.get(SocialAccount, x.account_id)
        assert post is not None and acct is not None
        post_cache[post.id], acct_cache[acct.id] = post, acct
        (pub,) = upsert_publications(
            db, post, [acct], x.at, batch_id=batch_id, generation=x.generation
        )
        if x.recycled_from is not None:
            pub.recycled_from_id = x.recycled_from
        if x.queue_id is not None:
            key = (x.queue_id, post.id)
            if key not in items:
                items[key] = _queue_item(db, x.queue_id, post.id, batch_id)
            pub.queue_item_id = items[key].id
        else:
            pub.queue_item_id = None
        out.append(pub)
    for post in post_cache.values():
        posts.refresh_status(db, post)
    if out:
        audit.record(
            db,
            actor,
            "schedule.committed",
            workspace_id=ws.id,
            entity_type="batch",
            entity_id=batch_id,
            after={
                "mode": plan.mode,
                "publications": len(out),
                "posts": len(post_cache),
                "first": min(p.scheduled_at for p in out).isoformat(),
                "last": max(p.scheduled_at for p in out).isoformat(),
            },
        )
    db.flush()
    return out


def _queue_item(db: Session, queue_id: uuid.UUID, post_id: uuid.UUID, batch_id: str) -> QueueItem:
    item = db.scalar(
        select(QueueItem).where(QueueItem.queue_id == queue_id, QueueItem.post_id == post_id)
    )
    if item is None:
        top = db.scalar(select(func.max(QueueItem.position)).where(QueueItem.queue_id == queue_id))
        item = QueueItem(
            queue_id=queue_id, post_id=post_id, position=(top or 0.0) + 1.0, batch_id=batch_id
        )
        db.add(item)
        db.flush()
    return item


def new_batch_id() -> str:
    return f"b_{uuid.uuid4().hex[:12]}"


# --- changes to the schedule ---------------------------------------------------------------------
def etag(pub: Publication) -> str:
    return etag_at(pub.updated_at)


def etag_at(updated_at: datetime) -> str:
    return f'"{int(ensure_utc(updated_at).timestamp() * 1000)}"'


def reschedule(
    db: Session,
    ws: Workspace,
    pub: Publication,
    at: datetime,
    actor: audit.Actor,
    *,
    if_match: str | None = None,
) -> Publication:
    if if_match and if_match != etag(pub):
        raise Problem(
            412,
            "edit_conflict",
            "This publication changed since you loaded it",
            hint="Reload and try again.",
        )
    if pub.state not in (
        PubState.SCHEDULED,
        PubState.RETRY_WAIT,
        PubState.DEFERRED,
        PubState.PAUSED,
    ):
        raise Problem(409, "not_reschedulable", f"Can't move a {pub.state} publication")
    at = _minute(at)
    if at < utcnow() - timedelta(minutes=1):
        raise Problem(422, "time_in_past", "That time is in the past")
    before = pub.scheduled_at
    pub.scheduled_at = at
    pub.next_attempt_at = at
    if pub.state in (PubState.RETRY_WAIT, PubState.DEFERRED):
        pub.state = PubState.SCHEDULED
    pub.queue_item_id = None  # pinned: queue reordering no longer moves it
    audit.record(
        db,
        actor,
        "publication.rescheduled",
        workspace_id=ws.id,
        entity_type="publication",
        entity_id=str(pub.id),
        before={"at": ensure_utc(before).isoformat()},
        after={"at": at.isoformat()},
    )
    db.flush()
    return pub


def recompute_queue(db: Session, ws: Workspace, q: Queue) -> int:
    """Reassign not-yet-started queued publications to slots in item order. Returns moves."""
    now = utcnow()
    rows = db.execute(
        select(Publication, QueueItem.position)
        .join(QueueItem, QueueItem.id == Publication.queue_item_id)
        .where(
            QueueItem.queue_id == q.id,
            Publication.state.in_(MOVABLE),
            Publication.phase.is_(None),
            Publication.attempt_count == 0,
            Publication.scheduled_at > now + LEAD,
        )
        .order_by(QueueItem.position, Publication.created_at)
    ).all()
    if not rows:
        return 0
    accts = {a.id: a for a in queue_accounts(db, q)}
    for pub, _ in rows:
        if pub.social_account_id not in accts:
            a = db.get(SocialAccount, pub.social_account_id)
            if a is not None:
                accts[a.id] = a
    movable_ids = {pub.id for pub, _ in rows}
    start = now + LEAD
    end = start + timedelta(days=HORIZON_DAYS)
    taken: dict[uuid.UUID, set[datetime]] = defaultdict(set)
    for aid, pid, at in db.execute(
        select(Publication.social_account_id, Publication.id, Publication.scheduled_at).where(
            Publication.social_account_id.in_(list(accts)),
            Publication.state.in_(OCCUPYING),
            Publication.scheduled_at >= start,
            Publication.scheduled_at < end,
        )
    ):
        if pid not in movable_ids:
            taken[aid].add(_minute(at))
    tz = queue_tz(ws, q)
    streams = {aid: slot_stream(q, tz, a, start) for aid, a in accts.items()}
    moves = 0
    for pub, _ in rows:
        aid = pub.social_account_id
        new_at = None
        for slot in streams[aid]:
            at = _minute(slot.at)
            if at not in taken[aid]:
                taken[aid].add(at)
                new_at = at
                break
        if new_at is not None and _minute(pub.scheduled_at) != new_at:
            pub.scheduled_at = new_at
            pub.next_attempt_at = new_at
            moves += 1
    db.flush()
    return moves


def reorder(
    db: Session, ws: Workspace, q: Queue, post_ids: list[uuid.UUID], actor: audit.Actor
) -> int:
    """Put these posts first, in this order; the rest keep their relative order."""
    items = list(
        db.scalars(select(QueueItem).where(QueueItem.queue_id == q.id).order_by(QueueItem.position))
    )
    by_post = {i.post_id: i for i in items}
    front = [by_post[p] for p in post_ids if p in by_post]
    rest = [i for i in items if i not in front]
    for n, item in enumerate([*front, *rest], start=1):
        item.position = float(n)
    db.flush()
    moved = recompute_queue(db, ws, q)
    audit.record(
        db,
        actor,
        "queue.reordered",
        workspace_id=ws.id,
        entity_type="queue",
        entity_id=str(q.id),
        after={"first": [str(p) for p in post_ids][:20], "moved": moved},
    )
    return moved


def undo_batch(db: Session, ws: Workspace, batch_id: str, actor: audit.Actor) -> dict[str, int]:
    """Cancel everything a batch scheduled that hasn't started; published posts stay."""
    pubs = list(
        db.scalars(
            select(Publication).where(
                Publication.workspace_id == ws.id, Publication.batch_id == batch_id
            )
        )
    )
    if not pubs:
        raise Problem(404, "batch_not_found", f"Batch '{batch_id}' not found")
    canceled = kept = 0
    touched: set[uuid.UUID] = set()
    for p in pubs:
        if p.state in (PubState.SCHEDULED, PubState.RETRY_WAIT, PubState.DEFERRED, PubState.PAUSED):
            p.state = PubState.CANCELED
            p.state_reason = f"undone ({batch_id})"
            p.next_attempt_at = None
            canceled += 1
            touched.add(p.post_id)
        else:
            kept += 1
    for item in db.scalars(select(QueueItem).where(QueueItem.batch_id == batch_id)):
        db.delete(item)
    for pid in touched:
        post = db.get(Post, pid)
        if post is not None:
            posts.refresh_status(db, post)
    audit.record(
        db,
        actor,
        "batch.undone",
        workspace_id=ws.id,
        entity_type="batch",
        entity_id=batch_id,
        after={"canceled": canceled, "kept": kept},
    )
    db.flush()
    return {"canceled": canceled, "kept": kept}


# --- coverage, runway and the daily minimum ------------------------------------------------------
@dataclass
class DayCount:
    account_id: uuid.UUID
    platform: str
    handle: str
    day: date
    planned: int
    published: int
    minimum: int

    @property
    def short(self) -> int:
        return max(0, self.minimum - self.planned)


def active_accounts(db: Session, ws: Workspace) -> list[SocialAccount]:
    return list(
        db.scalars(
            select(SocialAccount)
            .where(
                SocialAccount.workspace_id == ws.id,
                SocialAccount.status.in_([AccountStatus.ACTIVE, AccountStatus.NEEDS_REAUTH]),
            )
            .order_by(SocialAccount.platform, SocialAccount.handle)
        )
    )


def coverage(
    db: Session,
    ws: Workspace,
    start_day: date | None = None,
    days: int | None = None,
    accounts: list[SocialAccount] | None = None,
) -> list[DayCount]:
    """Per account and local day: posts planned (incl. published) vs the daily minimum."""
    days = days or get_settings().coverage_days
    accts = accounts if accounts is not None else active_accounts(db, ws)
    if not accts:
        return []
    bounds: dict[uuid.UUID, tuple[ZoneInfo, date, datetime, datetime]] = {}
    for a in accts:
        tz = acct_tz(ws, a)
        first = start_day or utcnow().astimezone(tz).date()
        lo, _ = sl.day_bounds(first, tz)
        _, hi = sl.day_bounds(first + timedelta(days=days - 1), tz)
        bounds[a.id] = (tz, first, lo, hi)
    lo_all = min(b[2] for b in bounds.values())
    hi_all = max(b[3] for b in bounds.values())
    counts: dict[uuid.UUID, dict[date, list[int]]] = defaultdict(
        lambda: defaultdict(lambda: [0, 0])
    )
    # One query for every account (not one per account): the calendar asks for 100+ at once.
    for acct_id, at, state in db.execute(
        select(Publication.social_account_id, Publication.scheduled_at, Publication.state).where(
            Publication.social_account_id.in_(list(bounds)),
            Publication.state.in_(OCCUPYING),
            Publication.scheduled_at >= lo_all,
            Publication.scheduled_at < hi_all,
        )
    ):
        tz, _, lo, hi = bounds[acct_id]
        at = ensure_utc(at)
        if not lo <= at < hi:
            continue
        c = counts[acct_id][sl.local_day(at, tz)]
        c[0] += 1
        if state == PubState.PUBLISHED:
            c[1] += 1
    out: list[DayCount] = []
    for a in accts:
        _, first, _, _ = bounds[a.id]
        for i in range(days):
            d = first + timedelta(days=i)
            planned, published = counts[a.id][d]
            out.append(DayCount(a.id, a.platform, a.handle, d, planned, published, a.daily_minimum))
    return out


def backlog(db: Session, ws: Workspace, acct: SocialAccount) -> list[Post]:
    """Approved posts that can go to this account and were never scheduled there."""
    scheduled = select(Publication.post_id).where(Publication.social_account_id == acct.id)
    candidates = db.scalars(
        select(Post)
        .where(
            Post.workspace_id == ws.id,
            Post.approved_at.is_not(None),
            Post.id.not_in(scheduled),
        )
        .order_by(Post.created_at)
    )
    return [p for p in candidates if compatible(p, acct) is None]


def runway(db: Session, ws: Workspace, acct: SocialAccount) -> dict[str, Any]:
    """Days of content left at the daily minimum: (future scheduled + backlog) / per-day."""
    now = utcnow()
    future = (
        db.scalar(
            select(func.count())
            .select_from(Publication)
            .where(
                Publication.social_account_id == acct.id,
                Publication.state.in_(ACTIVE_PUB_STATES),
                Publication.scheduled_at >= now,
            )
        )
        or 0
    )
    spare = len(backlog(db, ws, acct))
    recyclable = len(evergreen.candidates(db, ws, acct)) if evergreen.enabled(ws) else 0
    qs = queues_for_account(db, acct)
    slots_per_day = max((len(q.slots) / 7 for q in qs), default=0.0)
    per_day = max(slots_per_day, acct.daily_minimum, 1)
    return {
        "scheduled": future,
        "backlog": spare,
        "evergreen": recyclable,
        "days": round((future + spare + recyclable) / per_day, 1),
    }


def fill_short_days(
    db: Session, ws: Workspace, actor: audit.Actor, days: int | None = None
) -> dict[str, Any]:
    """Fill account-days below their minimum from the backlog, into that day's free slots.
    Returns what was filled and what is still short."""
    filled = 0
    batch_id = f"fill_{uuid.uuid4().hex[:10]}"
    now = utcnow()
    for a in active_accounts(db, ws):
        if a.status != AccountStatus.ACTIVE:
            continue
        short_days = [d for d in coverage(db, ws, days=days, accounts=[a]) if d.short]
        if not short_days:
            continue
        pool: list[tuple[Post, int, uuid.UUID | None]] = [(p, 0, None) for p in backlog(db, ws, a)]
        if evergreen.enabled(ws):  # backlog first, then proven posts after their cooldown
            pool += [(c.post, c.generation, c.source.id) for c in evergreen.candidates(db, ws, a)]
        if not pool:
            continue
        qs = queues_for_account(db, a) or [ensure_default_queue(db, ws)]
        q = next((x for x in qs if not x.paused and x.slots), None)
        if q is None:
            continue
        tz = queue_tz(ws, q)
        plan = Plan(mode="fill")
        lo_all, _ = sl.day_bounds(short_days[0].day, acct_tz(ws, a))
        _, hi_all = sl.day_bounds(short_days[-1].day, acct_tz(ws, a))
        taken = occupied(db, [a.id], lo_all, hi_all)[a.id]
        for d in short_days:
            need = d.short
            lo, hi = sl.day_bounds(d.day, acct_tz(ws, a))
            for slot in sl.iter_slots(template(q), tz, max(lo, now + LEAD), hi, offset_for(q, a)):
                if need == 0 or not pool:
                    break
                at = _minute(slot.at)
                if at in taken:
                    continue
                taken.add(at)
                post, gen, src = pool.pop(0)
                plan.assignments.append(
                    Assignment(post.id, a.id, a.platform, at, None if gen else q.id, gen, src)
                )
                need -= 1
        if plan.assignments:
            commit(db, ws, plan, actor, batch_id=batch_id)
            filled += len(plan.assignments)
    still = [d for d in coverage(db, ws, days=days) if d.short]
    return {"filled": filled, "batch": batch_id if filled else None, "short": still}


def check_coverage(db: Session, ws: Workspace) -> dict[str, Any]:
    """Hourly: fill short days, then alert about what is still short and about low runway."""
    from app.services import alerts

    res = fill_short_days(db, ws, audit.Actor.system("coverage"))
    short: list[DayCount] = res["short"]
    if short:
        lines = [
            f"{d.day:%a %b %d}: {d.platform} @{d.handle} {d.planned}/{d.minimum}" for d in short
        ]
        alerts.alert(
            db,
            ws,
            "coverage_short",
            f"{len(short)} day(s) below the daily minimum",
            "These days don't have enough posts yet:\n"
            + "\n".join(lines[:30])
            + "\n\nAdd content (or ask Claude to) and it fills these slots automatically.",
            dedupe=",".join(f"{d.account_id}:{d.day}" for d in short)[:60],
        )
    low = []
    threshold = get_settings().runway_alert_days
    for a in active_accounts(db, ws):
        r = runway(db, ws, a)
        if r["days"] < threshold:
            low.append(f"{a.platform} @{a.handle}: {r['days']} days left")
    if low:
        alerts.alert(
            db,
            ws,
            "runway_low",
            "Content is running low",
            "\n".join(low),
            dedupe=utcnow().date().isoformat(),
        )
    return {"filled": res["filled"], "short": len(short), "low_runway": len(low)}


# --- missed slots --------------------------------------------------------------------------------
def handle_missed_slots(db: Session) -> int:
    """Queued posts that are later than the grace period (e.g. the server was down or the kill
    switch was on) move to their queue's next free slot instead of bunching up. Posts with an
    exact time post late, flagged with a warning."""
    grace = timedelta(minutes=get_settings().missed_slot_grace_minutes)
    now = utcnow()
    late = list(
        db.scalars(
            select(Publication).where(
                Publication.state == PubState.SCHEDULED,
                Publication.phase.is_(None),
                Publication.attempt_count == 0,
                Publication.scheduled_at < now - grace,
            )
        )
    )
    moved = 0
    for pub in late:
        if pub.queue_item_id is None:
            msg = "posted late: missed its time"
            if msg not in (pub.warnings or []):
                pub.warnings = [*(pub.warnings or []), msg]
            continue
        item = db.get(QueueItem, pub.queue_item_id)
        acct = db.get(SocialAccount, pub.social_account_id)
        ws = db.get(Workspace, pub.workspace_id)
        q = db.get(Queue, item.queue_id) if item else None
        if q is None or acct is None or ws is None or not q.slots:
            continue
        start = now + LEAD
        taken = occupied(db, [acct.id], start, start + timedelta(days=60))[acct.id]
        for slot in slot_stream(q, queue_tz(ws, q), acct, start):
            at = _minute(slot.at)
            if at not in taken:
                before = pub.scheduled_at
                pub.scheduled_at = at
                pub.next_attempt_at = at
                pub.state_reason = "missed its slot; moved to the next one"
                audit.record(
                    db,
                    audit.Actor.system("scheduler"),
                    "publication.missed_slot",
                    workspace_id=ws.id,
                    entity_type="publication",
                    entity_id=str(pub.id),
                    before={"at": ensure_utc(before).isoformat()},
                    after={"at": at.isoformat()},
                )
                moved += 1
                break
    db.flush()
    return moved
