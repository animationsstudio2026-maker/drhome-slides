"""Stage 7: metric sync, aggregation, best times, CSV, evergreen recycling, API, CLI."""

from __future__ import annotations

import csv
import io
import json
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from app.cli import app as cli
from app.core.timeutil import utcnow
from app.db.models import (
    AccountSnapshot,
    Post,
    PostMetric,
    Publication,
    PubState,
    SocialAccount,
    Workspace,
)
from app.services import accounts, analytics, evergreen, media, posts, publisher, scheduling
from app.services.audit import Actor
from app.services.bootstrap import create_owner

ACTOR = Actor.system("test")
LA = ZoneInfo("America/Los_Angeles")


@pytest.fixture
def ws(db: Session) -> Workspace:
    _, w = create_owner(db, "an@example.com", "correct-horse-battery")
    return w


@pytest.fixture
def asset_id(db: Session, ws: Workspace, sample_video: Path) -> uuid.UUID:
    with sample_video.open("rb") as f:
        return media.ingest_stream(db, ws.id, f, "a.mp4", "video/mp4", ACTOR).id


def new_post(db: Session, ws: Workspace, asset_id: uuid.UUID, title: str) -> Post:
    post, _ = posts.create_post(
        db,
        ws,
        ACTOR,
        media_ids=[asset_id],
        title_internal=title,
        variants={"youtube": {"title": title, "caption": "c"}},
    )
    return post


def published(
    db: Session,
    post: Post,
    acct: SocialAccount,
    at: datetime,
    views: int,
    *,
    likes: int = 0,
    dry: bool = False,
    gen: int = 0,
    age_hours: int = 400,
) -> Publication:
    p = Publication(
        workspace_id=post.workspace_id,
        post_id=post.id,
        social_account_id=acct.id,
        platform=acct.platform,
        generation=gen,
        scheduled_at=at,
        published_at=at,
        state=PubState.PUBLISHED,
        idempotency_key=uuid.uuid4().hex,
        remote_id=f"r{uuid.uuid4().hex[:8]}",
        remote_url=f"https://example.com/{post.id}",
        dry_run=dry,
        checkpoint={},
        warnings=[],
        metrics={
            "views": views,
            "likes": likes,
            "engagement": analytics.engagement({"views": views, "likes": likes}),
            "age_hours": age_hours,
        },
    )
    db.add(p)
    db.flush()
    return p


# --- sync ----------------------------------------------------------------------------------------
def test_next_sync_schedule() -> None:
    t0 = datetime(2026, 1, 1, 12, tzinfo=UTC)
    assert analytics.next_sync(t0, t0) == t0 + timedelta(hours=1)
    assert analytics.next_sync(t0, t0 + timedelta(hours=1)) == t0 + timedelta(hours=24)
    assert analytics.next_sync(t0, t0 + timedelta(days=2)) == t0 + timedelta(days=7)
    assert analytics.next_sync(t0, t0 + timedelta(days=8)) == t0 + timedelta(days=30)
    assert analytics.next_sync(t0, t0 + timedelta(days=31)) == t0 + timedelta(days=37)
    assert analytics.next_sync(t0, t0 + timedelta(days=181)) is None


def test_publish_schedules_and_sync_stores_simulated_metrics(
    db: Session, ws: Workspace, asset_id: uuid.UUID
) -> None:
    acct = accounts.create_demo_account(db, ws, "youtube", ACTOR)
    post = new_post(db, ws, asset_id, "Synced")
    (pub,) = publisher.post_now(db, ws, post, [acct.id], ACTOR)
    db.refresh(pub)
    assert pub.state == PubState.PUBLISHED and pub.metrics_next_at is not None
    pub.metrics_next_at = utcnow() - timedelta(minutes=1)
    db.commit()
    out = analytics.sync_due(db)
    assert out == {"due": 1, "synced": 1, "failed": 0}
    db.refresh(pub)
    row = db.scalar(select(PostMetric).where(PostMetric.publication_id == pub.id))
    assert row is not None and row.simulated and row.views and pub.metrics["views"] == row.views
    assert pub.published_at and pub.metrics_next_at == pub.published_at + timedelta(hours=1)
    assert analytics.sync_due(db)["due"] == 0
    assert analytics.snapshot_accounts(db) == 1
    snap = db.scalar(select(AccountSnapshot))
    assert snap is not None and snap.followers and snap.posts == 1 and snap.simulated


# --- reports -------------------------------------------------------------------------------------
def test_overview_top_platforms_and_csv(db: Session, ws: Workspace, asset_id: uuid.UUID) -> None:
    yt = accounts.create_demo_account(db, ws, "youtube", ACTOR)
    ig = accounts.create_demo_account(db, ws, "instagram", ACTOR)
    now = utcnow()
    a = new_post(db, ws, asset_id, "=HYPERLINK(evil)")
    b = new_post(db, ws, asset_id, "Second")
    published(db, a, yt, now - timedelta(days=2), 1000, likes=100)
    published(db, b, ig, now - timedelta(days=3), 300, likes=30)
    published(db, b, yt, now - timedelta(days=40), 50)  # previous period
    published(db, a, ig, now - timedelta(days=1), 99999, dry=True)  # simulated: left out
    db.commit()
    ov = analytics.overview(db, ws, 28)
    assert ov["totals"]["posts"] == 2 and ov["totals"]["views"] == 1300
    assert ov["simulated"] is False and ov["totals"]["engagement"] == round(130 / 1300, 4)
    assert len(ov["daily"]) == 28
    top = analytics.top_posts(db, ws, 28)["posts"]
    assert [p["views"] for p in top] == [1000, 300] and top[0]["title"] == "=HYPERLINK(evil)"
    pf = analytics.platforms(db, ws, 28)["platforms"]
    assert {p["platform"]: p["views"] for p in pf} == {"instagram": 300, "youtube": 1000}
    rows = list(csv.DictReader(io.StringIO(analytics.export_csv(db, ws, 90))))
    assert len(rows) == 4  # the export keeps everything, flagged
    assert any(r["title"] == "'=HYPERLINK(evil)" for r in rows)  # no formula injection
    assert {r["dry_run"] for r in rows} == {"True", "False"}


def test_best_times_needs_twenty_mature_posts(
    db: Session, ws: Workspace, asset_id: uuid.UUID
) -> None:
    ws.timezone = "America/Los_Angeles"
    acct = accounts.create_demo_account(db, ws, "tiktok", ACTOR)
    post = new_post(db, ws, asset_id, "Many")
    base = datetime.now(LA).replace(hour=0, minute=5, second=0, microsecond=0) - timedelta(days=60)

    def at(day: int, hour: int) -> datetime:
        return (base + timedelta(days=day, hours=hour)).astimezone(UTC)

    for i in range(19):
        published(db, post, acct, at(i * 2, 9), 100, gen=i)
    published(db, post, acct, utcnow() - timedelta(days=2), 100, gen=99)  # not mature yet
    db.commit()
    bt = analytics.best_times(db, ws)
    assert not bt["enough"] and bt["posts"] == 19 and "Not enough data" in bt["message"]

    for i in range(19, 30):  # the 18:00 posts do 5x better
        published(db, post, acct, at(i * 2 - 30, 18), 500, gen=i)
    db.commit()
    bt = analytics.best_times(db, ws, platform="tiktok")
    assert bt["enough"] and bt["posts"] == 30
    assert bt["best"][0]["hour"] == 18 and bt["best"][0]["score"] > 2
    assert len(bt["heatmap"]) == 7 and len(bt["heatmap"][0]) == 24


# --- evergreen -----------------------------------------------------------------------------------
def test_evergreen_candidates_respect_percentile_cooldown_and_max(
    db: Session, ws: Workspace, asset_id: uuid.UUID
) -> None:
    acct = accounts.create_demo_account(db, ws, "youtube", ACTOR)
    now = utcnow()
    posts_ = [new_post(db, ws, asset_id, f"P{i}") for i in range(10)]
    for i, p in enumerate(posts_):  # P9 best ... P0 worst; all 40 days old
        published(db, p, acct, now - timedelta(days=40, hours=i), 100 * (i + 1))
    db.commit()
    evergreen.create_rule(
        db,
        ws,
        {"name": "top", "min_percentile": 80, "cooldown_days": 30, "max_recycles": 1},
        ACTOR,
    )
    cands = evergreen.candidates(db, ws, acct)
    assert [c.post.title_internal for c in cands] == ["P9", "P8"]  # top 20%
    assert all(c.generation == 1 for c in cands)

    # P9 was reposted 10 days ago: cooldown blocks it, and max_recycles=1 would too.
    published(db, posts_[9], acct, now - timedelta(days=10), 50, gen=1)
    db.commit()
    assert [c.post.title_internal for c in evergreen.candidates(db, ws, acct)] == ["P8"]

    with pytest.raises(Exception, match="at least 7 days"):
        evergreen.create_rule(db, ws, {"cooldown_days": 3}, ACTOR)


def test_short_days_fill_from_evergreen_exactly_once(
    db: Session, ws: Workspace, asset_id: uuid.UUID
) -> None:
    acct = accounts.create_demo_account(db, ws, "youtube", ACTOR)
    now = utcnow()
    star = new_post(db, ws, asset_id, "Star")
    src = published(db, star, acct, now - timedelta(days=90), 10_000)
    db.commit()
    evergreen.create_rule(db, ws, {"min_percentile": 0, "cooldown_days": 30}, ACTOR)

    res = scheduling.fill_short_days(db, ws, ACTOR, days=3)
    assert res["filled"] == 0  # evergreen fill is opt-in
    evergreen.set_fill(db, ws, True, ACTOR)
    assert scheduling.runway(db, ws, acct)["evergreen"] == 1
    res = scheduling.fill_short_days(db, ws, ACTOR, days=3)
    db.commit()
    assert res["filled"] == 1
    rep = db.scalar(
        select(Publication).where(Publication.post_id == star.id, Publication.generation == 1)
    )
    assert rep is not None and rep.state == PubState.SCHEDULED and rep.recycled_from_id == src.id
    assert scheduling.fill_short_days(db, ws, ACTOR, days=3)["filled"] == 0  # already planned
    # It publishes as its own generation, through the normal engine.
    rep.scheduled_at = rep.next_attempt_at = utcnow() - timedelta(seconds=1)
    db.commit()
    assert publisher.execute(rep.id).result == "published"


# --- API and CLI ---------------------------------------------------------------------------------
def test_api_and_cli(owner_client: Any, db: Session) -> None:
    client, h, owner = owner_client
    V1 = "/api/v1"
    r = client.get(f"{V1}/analytics/overview?days=7", headers=h)
    assert r.status_code == 200 and r.json()["totals"]["posts"] == 0
    assert client.get(f"{V1}/analytics/best-times", headers=h).json()["enough"] is False
    r = client.get(f"{V1}/analytics/export.csv", headers=h)
    assert r.status_code == 200 and r.text.startswith("published_local,platform")
    r = client.post(f"{V1}/evergreen-rules", json={"cooldown_days": 3}, headers=h)
    assert r.status_code == 422
    r = client.post(
        f"{V1}/evergreen-rules", json={"name": "Best", "platforms": ["tiktok"]}, headers=h
    )
    assert r.status_code == 201, r.text
    rid = r.json()["id"]
    r = client.patch(f"{V1}/evergreen-rules/{rid}", json={"min_percentile": 90}, headers=h)
    assert r.json()["min_percentile"] == 90
    r = client.put(f"{V1}/evergreen", json={"fill": True}, headers=h)
    assert r.json()["fill"] is True and len(r.json()["rules"]) == 1
    assert client.delete(f"{V1}/evergreen-rules/{rid}", headers=h).status_code == 204

    res = CliRunner().invoke(cli, ["--json", "analytics", "--days", "7", "--no-evergreen"])
    assert res.exit_code == 0, res.output
    out = json.loads(res.output.strip().splitlines()[-1])
    assert out["totals"]["posts"] == 0 and out["evergreen"]["fill"] is False
    assert "Not enough data" in out["best_times"]
