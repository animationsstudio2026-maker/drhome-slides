"""Instagram through the real publishing engine (live mode, respx). Nothing leaves the process."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import httpx
import pytest
import respx
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.timeutil import utcnow
from app.db.models import AccountStatus, Post, PubState, SocialAccount, Workspace
from app.platforms.instagram import GRAPH
from app.platforms.mock import SimulatedCrash
from app.services import accounts, media, posts, publisher
from tests.test_instagram_adapter import API, FakeGraph, routes
from tests.test_publisher import ACTOR, expire_lease, reload, schedule_now


def make_post(db: Session, ws: Workspace, video: Path, **variant: str) -> Post:
    with video.open("rb") as f:
        asset = media.ingest_stream(db, ws.id, f, "reel.mp4", "video/mp4", ACTOR)
    post, _ = posts.create_post(
        db, ws, ACTOR, media_ids=[asset.id], variants={"instagram": {"caption": "hi", **variant}}
    )
    return post


@pytest.fixture
def ws(db: Session) -> Workspace:
    from app.services.bootstrap import create_owner

    _, w = create_owner(db, "ig@example.com", "correct-horse-battery")
    return w


@pytest.fixture
def live_ig(db: Session, ws: Workspace, monkeypatch: pytest.MonkeyPatch) -> SocialAccount:
    monkeypatch.setenv("POSTPILOT_MODE", "live")
    monkeypatch.setenv("INSTAGRAM_APP_ID", "app")
    monkeypatch.setenv("INSTAGRAM_APP_SECRET", "secret")
    monkeypatch.setenv("INSTAGRAM_POLL_INTERVAL_S", "0")
    get_settings.cache_clear()
    acct = SocialAccount(
        workspace_id=ws.id,
        platform="instagram",
        external_id="IG1",
        handle="brand",
        mode="live",
        access_token="tok",
        access_expires_at=utcnow() + timedelta(days=50),
        scopes=[
            "instagram_business_basic",
            "instagram_business_content_publish",
            "instagram_business_manage_comments",
        ],
    )
    db.add(acct)
    db.commit()
    return acct


def test_live_reel_survives_crash_after_publish_and_posts_first_comment(
    db: Session, ws: Workspace, live_ig: SocialAccount, sample_video: Path
) -> None:
    post = make_post(db, ws, sample_video, first_comment="Link in bio")
    pub = schedule_now(db, post, live_ig)
    g = FakeGraph()
    real_publish = g.publish
    crashed = {"done": False}

    def publish_then_die(req: httpx.Request) -> httpx.Response:
        resp = real_publish(req)
        if not crashed["done"]:  # Instagram published it; the worker dies before saving
            crashed["done"] = True
            raise SimulatedCrash("worker died")
        return resp

    g.publish = publish_then_die  # type: ignore[method-assign]
    with respx.mock(assert_all_called=False) as m:
        m.get(url__regex=rf"^{API}/m1\?fields=id").respond(
            200, json={"id": "m1", "permalink": "https://www.instagram.com/reel/xyz/"}
        )
        comment = m.post(f"{API}/m1/comments").respond(200, json={"id": "cm1"})
        routes(m, g)
        with pytest.raises(SimulatedCrash):
            publisher.execute(pub.id)
        expire_lease(db, pub)
        out = publisher.execute(pub.id)
    assert out.result == "published"
    p = reload(db, pub)
    assert p.remote_id == "m1" and p.remote_url == "https://www.instagram.com/reel/xyz/"
    assert g.publish_calls == 1 and len(g.published) == 1  # never posted twice
    assert g.uploads, "localhost media goes up by resumable upload, not video_url"
    assert comment.call_count == 1


def test_live_publishing_limit_defers_not_fails(
    db: Session, ws: Workspace, live_ig: SocialAccount, sample_video: Path
) -> None:
    pub = schedule_now(db, make_post(db, ws, sample_video), live_ig)
    g = FakeGraph()
    g.quota_used = g.quota_total = 50
    with respx.mock(assert_all_called=False) as m:
        routes(m, g)
        publisher.execute(pub.id)
    p = reload(db, pub)
    assert p.state == PubState.DEFERRED
    assert p.next_attempt_at and p.next_attempt_at > utcnow() + timedelta(minutes=30)
    assert g.n == 0  # no container was made


def test_daily_refresh_keeps_quiet_accounts_alive(db: Session, live_ig: SocialAccount) -> None:
    live_ig.access_expires_at = utcnow() + timedelta(days=5)  # inside the 10-day margin
    db.commit()
    with respx.mock() as m:
        m.get(f"{GRAPH}/refresh_access_token").respond(
            200, json={"access_token": "renewed", "expires_in": 5184000}
        )
        out = accounts.refresh_due(db)
    assert out["refreshed"] == 1
    db.refresh(live_ig)
    assert live_ig.access_token == "renewed"
    assert live_ig.access_expires_at and live_ig.access_expires_at > utcnow() + timedelta(days=59)
    with respx.mock(assert_all_mocked=True):  # fresh now: nothing to do, no calls
        assert accounts.refresh_due(db)["refreshed"] == 0


def test_dead_token_marks_needs_reauth(db: Session, live_ig: SocialAccount) -> None:
    live_ig.access_expires_at = utcnow() + timedelta(days=1)
    db.commit()
    with respx.mock() as m:
        m.get(f"{GRAPH}/refresh_access_token").respond(
            400, json={"error": {"code": 190, "message": "Session has expired"}}
        )
        assert accounts.refresh_due(db)["failed"] == 1
    db.refresh(live_ig)
    assert live_ig.status == AccountStatus.NEEDS_REAUTH
