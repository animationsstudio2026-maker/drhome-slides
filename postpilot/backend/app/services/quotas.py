"""Quota tracker: reserve before a publish, commit on success, release on failure.

Rows are locked (FOR UPDATE on Postgres) so concurrent workers can't over-book a bucket. When the
platform itself reports the quota is gone, the bucket is marked exhausted until the window ends.
Dry-run publications never touch quotas.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.logging import get_logger
from app.core.timeutil import ensure_utc, utcnow
from app.db.models import QuotaBucket, QuotaLedger
from app.domain import quotas as q

log = get_logger(__name__)
RESET_SLACK = timedelta(minutes=2)


@dataclass
class Shortfall:
    bucket: str
    retry_at: datetime
    reason: str


def _bucket(db: Session, scope_key: str, platform: str, name: str, now: datetime) -> QuotaBucket:
    w = q.window(platform, now)
    stmt = select(QuotaBucket).where(
        QuotaBucket.scope_key == scope_key,
        QuotaBucket.bucket == name,
        QuotaBucket.window_start == w.start,
    )
    if db.get_bind().dialect.name == "postgresql":
        stmt = stmt.with_for_update()
    b = db.scalar(stmt)
    if b is None:
        lim = q.limits(platform, get_settings().quota_overrides)[name]
        b = QuotaBucket(
            scope_key=scope_key,
            bucket=name,
            window_start=w.start,
            window_end=w.end,
            limit=lim,
            used=0,
            reserved=0,
        )
        db.add(b)
        db.flush()
    return b


def reserve(
    db: Session, platform: str, scope_key: str | None, pub_id: uuid.UUID
) -> Shortfall | None:
    """Reserve one publish worth of units. Returns a Shortfall (and reserves nothing) if a
    bucket can't cover it. Re-reserving for the same publication is a no-op."""
    if not scope_key or not q.tracked(platform):
        return None
    now = utcnow()
    if db.scalar(
        select(QuotaLedger.id).where(
            QuotaLedger.publication_id == pub_id, QuotaLedger.kind == "reserve"
        )
    ) and not _settled(db, pub_id):
        return None
    cost = q.PUBLISH_COST[platform]
    buckets = {name: _bucket(db, scope_key, platform, name, now) for name in cost}
    for name, b in buckets.items():
        if b.exhausted_until and ensure_utc(b.exhausted_until) > now:
            return Shortfall(
                name, ensure_utc(b.exhausted_until), f"{platform} {name} quota used up"
            )
        if b.used + b.reserved + cost[name] > b.limit:
            return Shortfall(
                name,
                ensure_utc(b.window_end) + RESET_SLACK,
                f"{platform} {name} quota ({b.limit}/day) used up",
            )
    for name, b in buckets.items():
        b.reserved += cost[name]
        db.add(QuotaLedger(bucket_id=b.id, publication_id=pub_id, kind="reserve", units=cost[name]))
    db.flush()
    return None


def _settled(db: Session, pub_id: uuid.UUID) -> bool:
    kinds = db.scalars(select(QuotaLedger.kind).where(QuotaLedger.publication_id == pub_id)).all()
    return kinds.count("reserve") <= kinds.count("commit") + kinds.count("release")


def _open_reservations(db: Session, pub_id: uuid.UUID) -> list[QuotaLedger]:
    if _settled(db, pub_id):
        return []
    rows = db.scalars(
        select(QuotaLedger)
        .where(QuotaLedger.publication_id == pub_id, QuotaLedger.kind == "reserve")
        .order_by(QuotaLedger.at.desc())
    ).all()
    seen: set[uuid.UUID] = set()
    out = []
    for r in rows:  # latest reservation per bucket
        if r.bucket_id not in seen:
            seen.add(r.bucket_id)
            out.append(r)
    return out


def settle(db: Session, pub_id: uuid.UUID, *, success: bool) -> None:
    """Commit (success) or release (failure) this publication's open reservation."""
    for r in _open_reservations(db, pub_id):
        b = db.get(
            QuotaBucket, r.bucket_id, with_for_update=db.get_bind().dialect.name == "postgresql"
        )
        if b is None:
            continue
        b.reserved = max(0, b.reserved - r.units)
        if success:
            b.used += r.units
        db.add(
            QuotaLedger(
                bucket_id=b.id,
                publication_id=pub_id,
                kind="commit" if success else "release",
                units=r.units,
            )
        )
    db.flush()


def mark_exhausted(
    db: Session, platform: str, scope_key: str | None, until: datetime, bucket: str = "units"
) -> None:
    """The platform said the quota is gone: trust it until `until`."""
    if not scope_key or not q.tracked(platform):
        return
    b = _bucket(db, scope_key, platform, bucket, utcnow())
    b.exhausted_until = until
    db.add(
        QuotaLedger(bucket_id=b.id, kind="exhausted", units=0, meta={"until": until.isoformat()})
    )
    db.flush()
    log.warning("quota.exhausted", scope=scope_key, bucket=bucket, until=until.isoformat())


def usage(db: Session, scope_key: str, platform: str) -> dict[str, dict[str, int | str | None]]:
    now = utcnow()
    out: dict[str, dict[str, int | str | None]] = {}
    for name in q.limits(platform, get_settings().quota_overrides):
        b = _bucket(db, scope_key, platform, name, now)
        out[name] = {
            "used": b.used,
            "reserved": b.reserved,
            "limit": b.limit,
            "exhausted_until": b.exhausted_until.isoformat() if b.exhausted_until else None,
        }
    return out
