"""Metrics sync, aggregation, best times, CSV export and the weekly summary.

Sync schedule per publication: +1h, +24h, +7d, +30d after publishing, then weekly until 180 days.
Dry-run publications get simulated numbers from the mock adapter and are flagged `simulated`;
reports leave them out whenever real numbers exist for the same period.
"""

from __future__ import annotations

import csv
import io
import statistics
import uuid
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.logging import get_logger
from app.core.timeutil import ensure_utc, utcnow
from app.db.models import (
    AccountSnapshot,
    Post,
    PostMetric,
    PostVariant,
    Publication,
    PubState,
    SocialAccount,
    Workspace,
)
from app.platforms import registry
from app.platforms.base import AuthError, MetricSnapshot, PlatformError
from app.services import accounts as accounts_svc

log = get_logger(__name__)

SCHEDULE = [timedelta(hours=1), timedelta(hours=24), timedelta(days=7), timedelta(days=30)]
WEEKLY = timedelta(days=7)
STOP_AFTER = timedelta(days=180)
MATURE = timedelta(days=7)  # best times and evergreen use readings at least this old
BEST_TIME_MIN_POSTS = 20
FIELDS = ("views", "likes", "comments", "shares", "saves", "reach", "watch_time_s", "avg_view_s")


# --- sync ----------------------------------------------------------------------------------------
def next_sync(published_at: datetime, now: datetime) -> datetime | None:
    """The next reading time after `now`, or None once the post is older than 180 days."""
    published_at = ensure_utc(published_at)
    for step in SCHEDULE:
        at = published_at + step
        if at > now:
            return at
    at = published_at + SCHEDULE[-1]
    while at <= now:
        at += WEEKLY
    return at if at - published_at <= STOP_AFTER else None


def engagement(m: dict[str, Any]) -> float | None:
    views = m.get("views") or 0
    if not views:
        return None
    inter = sum(int(m.get(k) or 0) for k in ("likes", "comments", "shares", "saves"))
    return round(inter / views, 4)


def _due(db: Session, now: datetime, limit: int) -> list[Publication]:
    return list(
        db.scalars(
            select(Publication)
            .where(
                Publication.state == PubState.PUBLISHED,
                Publication.remote_id.is_not(None),
                Publication.metrics_next_at.is_not(None),
                Publication.metrics_next_at <= now,
            )
            .order_by(Publication.metrics_next_at)
            .limit(limit)
        )
    )


def backfill_schedule(db: Session) -> int:
    """Published posts from before metrics existed (or a lost schedule) get one."""
    now = utcnow()
    n = 0
    for pub in db.scalars(
        select(Publication).where(
            Publication.state == PubState.PUBLISHED,
            Publication.metrics_next_at.is_(None),
            Publication.metrics_at.is_(None),
            Publication.published_at.is_not(None),
        )
    ):
        assert pub.published_at is not None
        pub.metrics_next_at = next_sync(pub.published_at, now - timedelta(seconds=1))
        n += 1
    db.commit()
    return n


def store(db: Session, pub: Publication, snap: MetricSnapshot, now: datetime) -> PostMetric:
    vals = {k: getattr(snap, k) for k in FIELDS}
    published = ensure_utc(pub.published_at or pub.scheduled_at)
    row = PostMetric(
        workspace_id=pub.workspace_id,
        publication_id=pub.id,
        social_account_id=pub.social_account_id,
        platform=pub.platform,
        captured_at=now,
        age_hours=max(0, int((now - published).total_seconds() // 3600)),
        simulated=pub.dry_run,
        raw=snap.raw or {},
        **vals,
    )
    db.add(row)
    latest = {k: v for k, v in vals.items() if v is not None}
    latest["engagement"] = engagement(latest)
    latest["age_hours"] = row.age_hours
    pub.metrics = latest
    pub.metrics_at = now
    pub.metrics_next_at = next_sync(published, now)
    return row


def sync_due(db: Session, limit: int = 500) -> dict[str, int]:
    """Read metrics for every publication that is due, batched per account."""
    now = utcnow()
    pubs = _due(db, now, limit)
    by_acct: dict[uuid.UUID, list[Publication]] = defaultdict(list)
    for p in pubs:
        by_acct[p.social_account_id].append(p)
    out = {"due": len(pubs), "synced": 0, "failed": 0}
    for acct_id, group in by_acct.items():
        acct = db.get(SocialAccount, acct_id)
        if acct is None:
            continue
        for dry in (True, False):
            part = [p for p in group if p.dry_run is dry]
            if not part:
                continue
            adapter = registry.get_adapter(acct.platform, dry_run=dry)
            try:
                tokens = (
                    accounts_svc.TokenSet(access_token="demo")  # noqa: S106 - dry-run only
                    if dry
                    else accounts_svc.tokens_for(db, acct, adapter)
                )
                snaps = adapter.fetch_metrics(tokens, [str(p.remote_id) for p in part])
            except (AuthError, PlatformError) as exc:
                db.rollback()
                log.warning("metrics.sync_failed", account_id=str(acct_id), error=str(exc)[:200])
                for p in part:
                    p.metrics_next_at = now + timedelta(hours=1)
                out["failed"] += len(part)
                db.commit()
                continue
            got = {s.remote_id: s for s in snaps}
            for p in part:
                s = got.get(str(p.remote_id))
                if s is None:  # deleted or not visible: try again at the next step
                    p.metrics_next_at = next_sync(ensure_utc(p.published_at or now), now)
                    continue
                store(db, p, s, now)
                out["synced"] += 1
            db.commit()
    return out


def snapshot_accounts(db: Session) -> int:
    """Daily: followers (when the platform reports them) and total views per account."""
    now = utcnow()
    n = 0
    for acct in db.scalars(select(SocialAccount).where(SocialAccount.status == "active")):
        views = db.scalar(
            select(func.count())
            .select_from(Publication)
            .where(
                Publication.social_account_id == acct.id,
                Publication.state == PubState.PUBLISHED,
            )
        )
        total = sum(
            int((m or {}).get("views") or 0)
            for m in db.scalars(
                select(Publication.metrics).where(
                    Publication.social_account_id == acct.id,
                    Publication.state == PubState.PUBLISHED,
                )
            )
        )
        dry = accounts_svc.is_dry_run(acct)
        adapter = registry.get_adapter(acct.platform, dry_run=dry)
        stats: dict[str, Any] = {}
        fn = getattr(adapter, "account_stats", None)
        if fn is not None:
            try:
                tokens = (
                    accounts_svc.TokenSet(access_token="demo")  # noqa: S106
                    if dry
                    else accounts_svc.tokens_for(db, acct, adapter)
                )
                stats = fn(tokens, acct.external_id) or {}
            except PlatformError as exc:
                db.rollback()
                log.warning("snapshot.failed", account_id=str(acct.id), error=str(exc)[:200])
        db.add(
            AccountSnapshot(
                workspace_id=acct.workspace_id,
                social_account_id=acct.id,
                captured_at=now,
                followers=stats.get("followers"),
                total_views=total,
                posts=views,
                simulated=dry,
                raw=stats,
            )
        )
        n += 1
    db.commit()
    return n


# --- reading -------------------------------------------------------------------------------------
@dataclass
class Row:
    pub: Publication
    acct: SocialAccount
    post: Post
    title: str | None
    m: dict[str, Any]


def _tz(ws: Workspace) -> ZoneInfo:
    return ZoneInfo(ws.timezone or "UTC")


def window(ws: Workspace, days: int = 28, end: date | None = None) -> tuple[datetime, datetime]:
    tz = _tz(ws)
    last = end or utcnow().astimezone(tz).date()
    first = last - timedelta(days=days - 1)
    lo = datetime.combine(first, datetime.min.time(), tz)
    hi = datetime.combine(last + timedelta(days=1), datetime.min.time(), tz)
    return ensure_utc(lo), ensure_utc(hi)


def rows(
    db: Session,
    ws: Workspace,
    lo: datetime | None = None,
    hi: datetime | None = None,
    *,
    platform: str | None = None,
    account_id: uuid.UUID | None = None,
    simulated: bool | None = None,
) -> tuple[list[Row], bool]:
    """Published publications in [lo, hi) with their latest metrics.

    `simulated=None`: real data only if any exists, else simulated (so a dry-run install still
    shows its demo numbers). Returns (rows, includes_simulated).
    """
    q = (
        select(Publication, SocialAccount, Post)
        .join(SocialAccount, SocialAccount.id == Publication.social_account_id)
        .join(Post, Post.id == Publication.post_id)
        .where(Publication.workspace_id == ws.id, Publication.state == PubState.PUBLISHED)
    )
    if lo is not None:
        q = q.where(Publication.published_at >= lo)
    if hi is not None:
        q = q.where(Publication.published_at < hi)
    if platform:
        q = q.where(Publication.platform == platform)
    if account_id:
        q = q.where(Publication.social_account_id == account_id)
    found = list(db.execute(q).tuples())
    if simulated is None:
        simulated = not any(not p.dry_run for p, _, _ in found)
    if not simulated:
        found = [t for t in found if not t[0].dry_run]
    titles: dict[tuple[uuid.UUID, str], str | None] = {}
    post_ids = {post.id for _, _, post in found}
    if post_ids:
        for v in db.scalars(select(PostVariant).where(PostVariant.post_id.in_(post_ids))):
            titles.setdefault((v.post_id, v.platform), v.title or (v.caption or "")[:80] or None)
    out = [
        Row(
            p,
            a,
            post,
            titles.get((post.id, p.platform)) or post.title_internal,
            dict(p.metrics or {}),
        )
        for p, a, post in found
    ]
    return out, bool(simulated) and any(r.pub.dry_run for r in out)


def _sum(rs: Iterable[Row], key: str) -> int:
    return sum(int(r.m.get(key) or 0) for r in rs)


def _totals(rs: list[Row]) -> dict[str, Any]:
    t: dict[str, Any] = {k: _sum(rs, k) for k in ("views", "likes", "comments", "shares", "saves")}
    t["posts"] = len(rs)
    t["engagement"] = engagement(t)
    t["avg_views"] = round(t["views"] / len(rs)) if rs else 0
    return t


def overview(
    db: Session, ws: Workspace, days: int = 28, *, platform: str | None = None
) -> dict[str, Any]:
    lo, hi = window(ws, days)
    cur, sim = rows(db, ws, lo, hi, platform=platform)
    prev, _ = rows(db, ws, lo - (hi - lo), lo, platform=platform, simulated=sim or None)
    tz = _tz(ws)
    daily: dict[str, dict[str, int]] = {}
    for i in range(days):
        d = (lo.astimezone(tz) + timedelta(days=i)).date().isoformat()
        daily[d] = {"posts": 0, "views": 0}
    for r in cur:
        d = ensure_utc(r.pub.published_at or r.pub.scheduled_at).astimezone(tz).date().isoformat()
        if d in daily:
            daily[d]["posts"] += 1
            daily[d]["views"] += int(r.m.get("views") or 0)
    t, p = _totals(cur), _totals(prev)

    def change(k: str) -> float | None:
        return round((t[k] - p[k]) / p[k], 3) if p.get(k) else None

    return {
        "days": days,
        "from": lo.isoformat(),
        "to": hi.isoformat(),
        "totals": t,
        "previous": p,
        "change": {k: change(k) for k in ("views", "likes", "posts")},
        "daily": [{"day": d, **v} for d, v in daily.items()],
        "simulated": sim,
    }


def _post_out(r: Row, tz: ZoneInfo) -> dict[str, Any]:
    at = ensure_utc(r.pub.published_at or r.pub.scheduled_at)
    return {
        "publication_id": str(r.pub.id),
        "post_id": str(r.post.id),
        "platform": r.pub.platform,
        "account": r.acct.handle,
        "title": r.title,
        "published_at": at.isoformat(),
        "local": at.astimezone(tz).strftime("%a %Y-%m-%d %H:%M"),
        "url": r.pub.remote_url,
        "generation": r.pub.generation,
        "evergreen": r.post.evergreen_eligible,
        **{k: r.m.get(k) for k in ("views", "likes", "comments", "shares", "saves", "engagement")},
    }


def top_posts(
    db: Session,
    ws: Workspace,
    days: int = 28,
    *,
    sort: str = "views",
    limit: int = 20,
    platform: str | None = None,
) -> dict[str, Any]:
    lo, hi = window(ws, days)
    rs, sim = rows(db, ws, lo, hi, platform=platform)
    key = (
        sort if sort in ("views", "likes", "comments", "shares", "saves", "engagement") else "views"
    )
    rs.sort(key=lambda r: float(r.m.get(key) or 0), reverse=True)
    tz = _tz(ws)
    return {"sort": key, "posts": [_post_out(r, tz) for r in rs[:limit]], "simulated": sim}


def platforms(db: Session, ws: Workspace, days: int = 28) -> dict[str, Any]:
    lo, hi = window(ws, days)
    rs, sim = rows(db, ws, lo, hi)
    by_p: dict[str, list[Row]] = defaultdict(list)
    by_a: dict[uuid.UUID, list[Row]] = defaultdict(list)
    for r in rs:
        by_p[r.pub.platform].append(r)
        by_a[r.acct.id].append(r)
    return {
        "platforms": [{"platform": p, **_totals(v)} for p, v in sorted(by_p.items())],
        "accounts": [
            {
                "account_id": str(k),
                "platform": v[0].acct.platform,
                "handle": v[0].acct.handle,
                **_totals(v),
            }
            for k, v in by_a.items()
        ],
        "simulated": sim,
    }


def _relative_scores(rs: list[Row], metric: str) -> list[tuple[Row, float]]:
    """Each post's metric divided by its account's median, so big and small accounts compare."""
    by_acct: dict[uuid.UUID, list[float]] = defaultdict(list)
    vals: list[tuple[Row, float]] = []
    for r in rs:
        v = r.m.get(metric)
        if v is None:
            continue
        by_acct[r.acct.id].append(float(v))
        vals.append((r, float(v)))
    med = {k: statistics.median(v) for k, v in by_acct.items()}
    return [(r, v / med[r.acct.id] if med[r.acct.id] else 0.0) for r, v in vals]


def mature(rs: list[Row], now: datetime) -> list[Row]:
    return [
        r
        for r in rs
        if r.m
        and r.pub.published_at is not None
        and now - ensure_utc(r.pub.published_at) >= MATURE
        and int(r.m.get("age_hours") or 0) >= 24
    ]


def best_times(
    db: Session,
    ws: Workspace,
    *,
    platform: str | None = None,
    account_id: uuid.UUID | None = None,
    metric: str = "views",
    days: int = 180,
) -> dict[str, Any]:
    """Weekday-by-hour heatmap of relative performance, from posts with mature metrics."""
    lo, hi = window(ws, days)
    rs, sim = rows(db, ws, lo, hi, platform=platform, account_id=account_id)
    rs = mature(rs, utcnow())
    base = {
        "platform": platform,
        "metric": metric,
        "posts": len(rs),
        "simulated": sim,
        "need": BEST_TIME_MIN_POSTS,
        "timezone": ws.timezone,
    }
    if len(rs) < BEST_TIME_MIN_POSTS:
        return {
            **base,
            "enough": False,
            "message": f"Not enough data yet: {len(rs)} of {BEST_TIME_MIN_POSTS} posts with "
            "metrics at least a week old.",
        }
    tz = _tz(ws)
    cells: dict[tuple[int, int], list[float]] = defaultdict(list)
    for r, score in _relative_scores(rs, metric):
        at = ensure_utc(r.pub.published_at or r.pub.scheduled_at).astimezone(tz)
        cells[(at.weekday(), at.hour)].append(score)
    heat: list[list[float | None]] = [[None for _ in range(24)] for _ in range(7)]
    counts = [[0 for _ in range(24)] for _ in range(7)]
    for (wd, h), v in cells.items():
        heat[wd][h] = round(statistics.mean(v), 2)
        counts[wd][h] = len(v)
    best: list[dict[str, Any]] = sorted(
        (
            {"weekday": wd, "hour": h, "score": round(statistics.mean(v), 2), "posts": len(v)}
            for (wd, h), v in cells.items()
            if len(v) >= 2
        ),
        key=lambda c: (-c["score"], -c["posts"]),
    )[:5]
    days_ = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
    for b in best:
        b["label"] = f"{days_[int(b['weekday'])]} {int(b['hour']):02d}:00"
    return {**base, "enough": True, "heatmap": heat, "counts": counts, "best": best}


def export_csv(db: Session, ws: Workspace, days: int = 90) -> str:
    lo, hi = window(ws, days)
    rs, _ = rows(db, ws, lo, hi, simulated=True)
    tz = _tz(ws)
    buf = io.StringIO()
    cols = [
        "published_local",
        "platform",
        "account",
        "title",
        "url",
        "views",
        "likes",
        "comments",
        "shares",
        "saves",
        "reach",
        "engagement",
        "generation",
        "dry_run",
        "publication_id",
        "post_id",
    ]
    w = csv.writer(buf)
    w.writerow(cols)
    for r in sorted(rs, key=lambda x: ensure_utc(x.pub.published_at or x.pub.scheduled_at)):
        at = ensure_utc(r.pub.published_at or r.pub.scheduled_at).astimezone(tz)
        w.writerow(
            [
                at.strftime("%Y-%m-%d %H:%M"),
                r.pub.platform,
                r.acct.handle,
                _safe(r.title or ""),
                r.pub.remote_url or "",
                *[
                    r.m.get(k, "")
                    for k in (
                        "views",
                        "likes",
                        "comments",
                        "shares",
                        "saves",
                        "reach",
                        "engagement",
                    )
                ],
                r.pub.generation,
                r.pub.dry_run,
                str(r.pub.id),
                str(r.post.id),
            ]
        )
    return buf.getvalue()


def _safe(s: str) -> str:
    """Stop spreadsheet formula injection in exported text."""
    return "'" + s if s[:1] in ("=", "+", "-", "@", "\t", "\r") else s


# --- weekly summary ------------------------------------------------------------------------------
def weekly_summary(db: Session, ws: Workspace) -> str:
    from app.services import scheduling

    ov = overview(db, ws, 7)
    t = ov["totals"]
    lines = [
        f"Last 7 days: {t['posts']} posts, {t['views']:,} views, {t['likes']:,} likes"
        + (
            f" ({ov['change']['views']:+.0%} views vs the week before)"
            if ov["change"]["views"] is not None
            else ""
        ),
    ]
    if ov["simulated"]:
        lines.append("(Simulated dry-run numbers: no live accounts yet.)")
    top = top_posts(db, ws, 7, limit=3)["posts"]
    if top:
        lines.append("\nTop posts:")
        lines += [
            f"- {p['platform']} @{p['account']}: {p['title'] or '(untitled)'} — "
            f"{p['views'] or 0:,} views {p['url'] or ''}"
            for p in top
        ]
    bt = best_times(db, ws)
    if bt["enough"] and bt["best"]:
        lines.append("\nBest times so far: " + ", ".join(b["label"] for b in bt["best"][:3]))
    lines.append("\nRunway:")
    for a in scheduling.active_accounts(db, ws):
        r = scheduling.runway(db, ws, a)
        lines.append(f"- {a.platform} @{a.handle}: {r['days']} days of content")
    return "\n".join(lines)


def send_weekly(db: Session) -> int:
    """Hourly beat: on Monday after 08:00 local time, send each workspace its summary once."""
    from app.services import alerts

    sent = 0
    for ws in db.scalars(select(Workspace)):
        if not (ws.analytics_settings or {}).get("weekly_summary", True):
            continue
        local = utcnow().astimezone(_tz(ws))
        if local.weekday() != 0 or local.hour < 8:
            continue
        year, week, _ = local.isocalendar()
        if alerts.alert(
            db,
            ws,
            "weekly_summary",
            f"Your week on PostPilot ({ws.name})",
            weekly_summary(db, ws),
            dedupe=f"{year}-W{week}",
        ):
            sent += 1
    db.commit()
    return sent
