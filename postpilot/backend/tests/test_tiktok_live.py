"""TikTok through the real publishing engine (live mode, respx). Nothing leaves the process."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest
import respx
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.errors import Problem
from app.core.timeutil import utcnow
from app.db.models import Post, PubState, SocialAccount, Workspace
from app.platforms.tiktok import TOKEN_URL
from app.services import accounts, media, posts, publisher
from tests.test_publisher import ACTOR, reload, schedule_now
from tests.test_tiktok_adapter import SETTINGS, FakeTikTok, routes


@pytest.fixture
def ws(db: Session) -> Workspace:
    from app.services.bootstrap import create_owner

    _, w = create_owner(db, "tt@example.com", "correct-horse-battery")
    return w


@pytest.fixture
def live_tt(db: Session, ws: Workspace, monkeypatch: pytest.MonkeyPatch) -> SocialAccount:
    monkeypatch.setenv("POSTPILOT_MODE", "live")
    monkeypatch.setenv("TIKTOK_CLIENT_KEY", "ck")
    monkeypatch.setenv("TIKTOK_CLIENT_SECRET", "cs")
    monkeypatch.setenv("TIKTOK_POLL_INTERVAL_S", "0")
    get_settings.cache_clear()
    acct = SocialAccount(
        workspace_id=ws.id,
        platform="tiktok",
        external_id="oid",
        handle="brand",
        mode="live",
        access_token="old",
        refresh_token="rft",
        access_expires_at=utcnow() - timedelta(minutes=1),
        refresh_expires_at=utcnow() + timedelta(days=300),
        scopes=["video.publish"],
    )
    db.add(acct)
    db.commit()
    return acct


def make_post(db: Session, ws: Workspace, video: Path, **opts: object) -> Post:
    with video.open("rb") as f:
        asset = media.ingest_stream(db, ws.id, f, "t.mp4", "video/mp4", ACTOR)
    post, _ = posts.create_post(
        db,
        ws,
        ACTOR,
        media_ids=[asset.id],
        variants={"tiktok": {"caption": "hi #fyp", "options": opts}},
    )
    return post


def test_settings_are_saved_validated_and_used(
    db: Session, ws: Workspace, live_tt: SocialAccount, sample_video: Path
) -> None:
    pub = schedule_now(db, make_post(db, ws, sample_video), live_tt)
    t = FakeTikTok()
    with respx.mock(assert_all_called=False) as m:
        m.post(TOKEN_URL).respond(
            200,
            json={
                "access_token": "fresh",
                "refresh_token": "rft2",
                "expires_in": 86400,
                "refresh_expires_in": 31536000,
                "open_id": "oid",
                "scope": "video.publish",
            },
        )
        routes(m, t)
        assert publisher.execute(pub.id).result != "published"  # no privacy chosen yet
        assert reload(db, pub).last_error_code == "tiktok_settings_required"
        assert not t.inits

        with pytest.raises(Problem) as ei:
            accounts.update_account(
                db, live_tt, {"tiktok_settings": {**SETTINGS, "music_consent": False}}, ACTOR
            )
        assert ei.value.code == "music_consent_required"
        accounts.update_account(db, live_tt, {"tiktok_settings": dict(SETTINGS)}, ACTOR)

        pub2 = schedule_now(db, make_post(db, ws, sample_video), live_tt)
        out = publisher.execute(pub2.id)
    assert out.result == "published"
    p = reload(db, pub2)
    assert p.remote_id == "7311" and p.remote_url == "https://www.tiktok.com/@brand/video/7311"
    assert t.inits[0]["post_info"]["privacy_level"] == "PUBLIC_TO_EVERYONE"
    db.refresh(live_tt)
    assert live_tt.access_token == "fresh" and live_tt.refresh_token == "rft2"  # rotated


def test_daily_cap_defers(
    db: Session, ws: Workspace, live_tt: SocialAccount, sample_video: Path
) -> None:
    live_tt.access_expires_at = utcnow() + timedelta(hours=10)
    live_tt.platform_meta = {"post_settings": SETTINGS}
    db.commit()
    pub = schedule_now(db, make_post(db, ws, sample_video), live_tt)
    with respx.mock(assert_all_called=False) as m:
        from tests.test_tiktok_adapter import API, CREATOR, err, ok

        m.post(f"{API}/v2/post/publish/creator_info/query/").mock(return_value=ok(CREATOR))
        m.post(f"{API}/v2/post/publish/video/init/").mock(
            return_value=err(403, "spam_risk_too_many_posts")
        )
        publisher.execute(pub.id)
    p = reload(db, pub)
    assert p.state == PubState.DEFERRED
    assert p.next_attempt_at and p.next_attempt_at > utcnow() + timedelta(hours=3)


def test_creator_info_for_demo_and_refresh_policy(
    db: Session, ws: Workspace, live_tt: SocialAccount
) -> None:
    demo = accounts.create_demo_account(db, ws, "tiktok", ACTOR)
    info = accounts.creator_info(db, demo)
    assert info["demo"] and "SELF_ONLY" in info["privacy_level_options"]
    # An expired 24 h access token alone isn't renewed in the background (it is before a post);
    # a refresh token near its end is.
    with respx.mock(assert_all_mocked=True):
        assert accounts.refresh_due(db)["refreshed"] == 0
    live_tt.refresh_expires_at = utcnow() + timedelta(days=10)
    db.commit()
    with respx.mock() as m:
        m.post(TOKEN_URL).respond(
            200,
            json={
                "access_token": "a",
                "refresh_token": "r",
                "expires_in": 86400,
                "refresh_expires_in": 31536000,
                "scope": "",
            },
        )
        assert accounts.refresh_due(db)["refreshed"] == 1
    db.refresh(live_tt)
    assert live_tt.refresh_expires_at and live_tt.refresh_expires_at > utcnow() + timedelta(
        days=300
    )
