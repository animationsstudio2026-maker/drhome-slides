"""Publishing engine: exactly-once under crashes, retry policy, safety gates."""

from __future__ import annotations

import os
import uuid
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.timeutil import utcnow
from app.db.models import (
    AccountStatus,
    AuditLog,
    Post,
    Publication,
    PublishAttempt,
    PubState,
    SocialAccount,
    Workspace,
)
from app.platforms.mock import MockAdapter, SimulatedCrash
from app.platforms.youtube import TOKEN_URL, UPLOAD_URL
from app.services import accounts, media, posts, publisher
from app.services.audit import Actor
from app.services.bootstrap import create_owner
from app.services.system import KILL_SWITCH, set_state

ACTOR = Actor.system("test")


@pytest.fixture
def ws(db: Session) -> Workspace:
    _, ws = create_owner(db, "pub@example.com", "correct-horse-battery")
    return ws


@pytest.fixture
def acct(db: Session, ws: Workspace) -> SocialAccount:
    return accounts.create_demo_account(db, ws, "youtube", ACTOR)


def make_post(db: Session, ws: Workspace, video: Path, **variant: Any) -> Post:
    with video.open("rb") as f:
        asset = media.ingest_stream(db, ws.id, f, "short.mp4", "video/mp4", ACTOR)
    post, _ = posts.create_post(
        db,
        ws,
        ACTOR,
        media_ids=[asset.id],
        variants={"youtube": {"title": "Test short", "caption": "hello", **variant}},
    )
    return post


def schedule_now(db: Session, post: Post, acct: SocialAccount) -> Publication:
    (pub,) = publisher.upsert_publications(db, post, [acct], utcnow())
    db.commit()
    return pub


def reload(db: Session, pub: Publication) -> Publication:
    db.expire_all()
    p = db.get(Publication, pub.id)
    assert p is not None
    return p


def expire_lease(db: Session, pub: Publication) -> None:
    pub = reload(db, pub)
    pub.lease_expires_at = utcnow() - timedelta(seconds=1)
    db.commit()


def test_dry_run_publish_end_to_end(
    db: Session, ws: Workspace, acct: SocialAccount, sample_video: Path
) -> None:
    post = make_post(db, ws, sample_video, first_comment="Link in bio")
    pubs = publisher.post_now(db, ws, post, [acct.id], ACTOR)  # eager Celery runs it inline
    pub = reload(db, pubs[0])
    assert pub.state == PubState.PUBLISHED
    assert pub.remote_url and pub.remote_url.startswith("dryrun://youtube/")
    assert pub.verified_at is not None
    assert pub.checkpoint["comment_id"].startswith("dry-comment")
    assert pub.dry_run is True
    assert MockAdapter.ledger[pub.idempotency_key] == 1
    db.refresh(post)
    assert post.status == "published"
    attempts = db.scalars(
        select(PublishAttempt).where(PublishAttempt.publication_id == pub.id)
    ).all()
    assert [a.outcome for a in attempts] == ["published"]
    actions = set(db.scalars(select(AuditLog.action)))
    assert {"post.created", "post.publish_now", "publication.published"} <= actions


CRASH_POINTS = [
    "uploaded",
    "publish_requested",
    "after_remote",
    "published",
    "verified",
    "comment_posted",
]


@pytest.mark.parametrize("point", CRASH_POINTS)
def test_crash_at_every_checkpoint_publishes_exactly_once(
    db: Session,
    ws: Workspace,
    acct: SocialAccount,
    sample_video: Path,
    point: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    post = make_post(db, ws, sample_video, first_comment="hi")
    pub = schedule_now(db, post, acct)

    if point == "after_remote":  # dies after the platform accepted it, before we recorded it
        v = post.variants[0]
        v.options = {"mock": {"crash": "after_remote"}}
        db.commit()
    else:
        original = publisher._run
        state = {"armed": True}

        def run_with_crash(db_: Session, pub_: Publication, owner: str) -> publisher.Outcome:
            real_commit = db_.commit

            def commit() -> None:
                real_commit()
                if state["armed"] and db_.get(Publication, pub_.id).phase == point:  # type: ignore[union-attr]
                    state["armed"] = False
                    raise SimulatedCrash(point)

            db_.commit = commit  # type: ignore[method-assign]
            try:
                return original(db_, pub_, owner)
            finally:
                db_.commit = real_commit  # type: ignore[method-assign]

        monkeypatch.setattr(publisher, "_run", run_with_crash)

    with pytest.raises(SimulatedCrash):
        publisher.execute(pub.id, owner="worker-a")
    # Where the crash landed decides who finishes the job: the dispatcher (still publishing)
    # or the follow-up runner (already published; verify/comment pending).
    after_publish = reload(db, pub).state == PubState.PUBLISHED
    assert after_publish == (point in ("verified", "comment_posted")) or point == "published"
    if not after_publish:
        assert reload(db, pub).state == PubState.PUBLISHING  # the lease is still held
        # Another worker can't take it while the lease is valid...
        assert publisher.execute(pub.id, owner="worker-b").result == "skipped_claim"
        # ...but after the lease expires the dispatcher re-runs it.
        expire_lease(db, pub)
        assert pub.id in publisher.due_ids(db)
        assert publisher.execute(pub.id, owner="worker-b").result == "published"
    else:
        # Already published; verify/comment are finished by the follow-up runner.
        p = reload(db, pub)
        assert p.state == PubState.PUBLISHED and p.needs_followup
        assert publisher.run_followup(pub.id, owner="worker-b") == "skipped_claim"  # lease held
        expire_lease(db, pub)
        p = reload(db, pub)
        p.updated_at = utcnow() - timedelta(minutes=5)
        db.commit()
        assert pub.id in publisher.followup_ids(db)
        assert pub.id not in publisher.due_ids(db)
        assert publisher.run_followup(pub.id, owner="worker-b") == "done"
    pub = reload(db, pub)
    assert not pub.needs_followup and pub.verified_at is not None
    assert pub.state == PubState.PUBLISHED
    assert MockAdapter.ledger[pub.idempotency_key] == 1, "published more than once"
    assert pub.checkpoint.get("comment_id")


def test_transient_errors_back_off_then_fail(
    db: Session,
    ws: Workspace,
    acct: SocialAccount,
    sample_video: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PUBLISH_MAX_ATTEMPTS", "3")
    get_settings.cache_clear()
    post = make_post(db, ws, sample_video, options={"mock": {"fail": "transient"}})
    pub = schedule_now(db, post, acct)
    for n in (1, 2):
        assert publisher.execute(pub.id).result == "retry"
        p = reload(db, pub)
        assert p.state == PubState.RETRY_WAIT and p.attempt_count == n
        assert p.next_attempt_at and p.next_attempt_at > utcnow()
        assert publisher.execute(pub.id).result == "skipped_claim"  # not due yet
        p.next_attempt_at = utcnow() - timedelta(seconds=1)
        db.commit()
    assert publisher.execute(pub.id).result == "failed"
    p = reload(db, pub)
    assert p.state == PubState.FAILED and "gave up after 3" in (p.state_reason or "")
    db.refresh(post)
    assert post.status == "failed"
    # One-click retry keeps the checkpoint and re-queues it.
    v = post.variants[0]
    v.options = {}
    db.commit()
    publisher.change_publication(db, p, "retry", ACTOR)
    assert reload(db, pub).state == PubState.PUBLISHED


def test_rate_limit_defers_without_counting_attempts(
    db: Session, ws: Workspace, acct: SocialAccount, sample_video: Path
) -> None:
    post = make_post(
        db, ws, sample_video, options={"mock": {"fail": "rate_limited", "retry_minutes": 90}}
    )
    pub = schedule_now(db, post, acct)
    assert publisher.execute(pub.id).result == "deferred"
    p = reload(db, pub)
    assert p.state == PubState.DEFERRED and p.attempt_count == 0
    assert p.next_attempt_at and p.next_attempt_at > utcnow() + timedelta(minutes=85)
    assert pub.id not in publisher.due_ids(db)


def test_permanent_error_fails_immediately(
    db: Session, ws: Workspace, acct: SocialAccount, sample_video: Path
) -> None:
    post = make_post(db, ws, sample_video, options={"mock": {"fail": "permanent"}})
    pub = schedule_now(db, post, acct)
    assert publisher.execute(pub.id).result == "failed"
    assert reload(db, pub).attempt_count == 0


def test_kill_switch_holds_publication(
    db: Session, ws: Workspace, acct: SocialAccount, sample_video: Path
) -> None:
    post = make_post(db, ws, sample_video)
    pub = schedule_now(db, post, acct)
    set_state(db, KILL_SWITCH, {"enabled": True})
    db.commit()
    assert publisher.dispatch_once() == 0
    assert publisher.execute(pub.id).result == "halted"
    p = reload(db, pub)
    assert p.state == PubState.SCHEDULED and p.state_reason == "kill_switch_global"
    assert MockAdapter.ledger[p.idempotency_key] == 0


def test_paused_account_pauses_publication(
    db: Session, ws: Workspace, acct: SocialAccount, sample_video: Path
) -> None:
    post = make_post(db, ws, sample_video)
    pub = schedule_now(db, post, acct)
    acct.status = AccountStatus.PAUSED
    db.commit()
    assert pub.id not in publisher.due_ids(db)
    assert publisher.execute(pub.id).result == "paused"


def test_claim_is_exclusive(
    db: Session, ws: Workspace, acct: SocialAccount, sample_video: Path
) -> None:
    post = make_post(db, ws, sample_video)
    pub = schedule_now(db, post, acct)
    assert publisher.claim(db, pub.id, "a") is True
    assert publisher.claim(db, pub.id, "b") is False


def test_cancel_pause_resume(
    db: Session, ws: Workspace, acct: SocialAccount, sample_video: Path
) -> None:
    post = make_post(db, ws, sample_video)
    (pub,) = publisher.upsert_publications(db, post, [acct], utcnow() + timedelta(days=1))
    db.commit()
    publisher.change_publication(db, pub, "pause", ACTOR)
    assert reload(db, pub).state == PubState.PAUSED
    publisher.change_publication(db, reload(db, pub), "resume", ACTOR)
    assert reload(db, pub).state == PubState.SCHEDULED
    publisher.change_publication(db, reload(db, pub), "cancel", ACTOR)
    assert reload(db, pub).state == PubState.CANCELED
    db.refresh(post)
    assert post.status == "approved"


# --- live YouTube through the engine (respx) ---------------------------------------------------
@pytest.fixture
def live_youtube(db: Session, ws: Workspace, monkeypatch: pytest.MonkeyPatch) -> SocialAccount:
    monkeypatch.setenv("POSTPILOT_MODE", "live")
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "cid-123.apps.googleusercontent.com")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "secret")
    monkeypatch.setenv("YOUTUBE_CHUNK_SIZE_MB", "1")
    get_settings.cache_clear()
    acct = SocialAccount(
        workspace_id=ws.id,
        platform="youtube",
        external_id="UC1",
        handle="@real",
        mode="live",
        access_token="expired-token",
        refresh_token="refresh-1",
        access_expires_at=utcnow() - timedelta(minutes=1),
        scopes=["https://www.googleapis.com/auth/youtube.upload"],
    )
    db.add(acct)
    db.commit()
    return acct


def test_live_youtube_refreshes_token_uploads_and_survives_crash(
    db: Session,
    ws: Workspace,
    live_youtube: SocialAccount,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(media, "probe", lambda _p: {})  # random bytes, not a real video
    clip = tmp_path / "big.mp4"
    clip.write_bytes(os.urandom(1024 * 1024 * 2 + 10))  # 3 chunks of 1 MiB
    post = make_post(db, ws, clip)
    pub = schedule_now(db, post, live_youtube)
    received = {"n": 0, "sessions": 0, "crashed": False}
    total = clip.stat().st_size
    session_url = f"{UPLOAD_URL}?uploadType=resumable&upload_id=abc"

    def start(req: httpx.Request) -> httpx.Response:
        assert req.headers["authorization"] == "Bearer fresh-token"
        received["sessions"] += 1
        return httpx.Response(200, headers={"Location": session_url})

    def put(req: httpx.Request) -> httpx.Response:
        cr = req.headers["content-range"]
        if cr.startswith("bytes */"):
            return httpx.Response(308, headers={"Range": f"bytes=0-{received['n'] - 1}"})
        end = int(cr.split(" ")[1].split("/")[0].split("-")[1])
        received["n"] = end + 1
        if received["n"] >= total:
            return httpx.Response(201, json={"id": "yt-vid-1"})
        if not received["crashed"]:  # the worker dies after the first chunk lands
            received["crashed"] = True
            raise SimulatedCrash("worker died")
        return httpx.Response(308, headers={"Range": f"bytes=0-{received['n'] - 1}"})

    with respx.mock(assert_all_called=False) as m:
        m.post(TOKEN_URL).respond(200, json={"access_token": "fresh-token", "expires_in": 3600})
        m.post(url__startswith=UPLOAD_URL).mock(side_effect=start)
        m.put(url__startswith=UPLOAD_URL).mock(side_effect=put)
        m.get("https://www.googleapis.com/youtube/v3/videos").respond(
            200,
            json={
                "items": [
                    {
                        "id": "yt-vid-1",
                        "status": {"uploadStatus": "uploaded", "privacyStatus": "public"},
                    }
                ]
            },
        )
        with pytest.raises(SimulatedCrash):
            publisher.execute(pub.id)
        expire_lease(db, pub)
        out = publisher.execute(pub.id)
    assert out.result == "published"
    p = reload(db, pub)
    assert p.remote_id == "yt-vid-1" and p.remote_url == "https://www.youtube.com/shorts/yt-vid-1"
    assert p.dry_run is False and p.verified_at is not None
    assert received["sessions"] == 1  # resumed the same session, no second upload
    db.refresh(live_youtube)
    assert live_youtube.access_token == "fresh-token"  # refreshed and stored encrypted


def test_live_auth_failure_pauses_account_and_resumes_on_reconnect(
    db: Session, ws: Workspace, live_youtube: SocialAccount, sample_video: Path
) -> None:
    post = make_post(db, ws, sample_video)
    pub = schedule_now(db, post, live_youtube)
    with respx.mock(assert_all_called=False) as m:
        m.post(TOKEN_URL).respond(400, json={"error": "invalid_grant"})
        assert publisher.execute(pub.id).result == "paused"
    db.refresh(live_youtube)
    assert live_youtube.status == AccountStatus.NEEDS_REAUTH
    p = reload(db, pub)
    assert p.state == PubState.PAUSED and p.state_reason == "account_needs_reauth"
    # Reconnecting the same channel resumes everything that was paused for auth.
    from app.platforms.base import AccountInfo, TokenSet

    accounts.upsert_connected(
        db,
        ws,
        "youtube",
        TokenSet(
            access_token="new", refresh_token="r2", access_expires_at=utcnow() + timedelta(hours=1)
        ),
        AccountInfo(external_id="UC1", handle="@real"),
        ACTOR,
    )
    assert reload(db, pub).state == PubState.SCHEDULED


def test_dry_run_install_never_calls_real_api(
    db: Session,
    ws: Workspace,
    live_youtube: SocialAccount,
    sample_video: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("POSTPILOT_MODE", "dry_run")
    get_settings.cache_clear()
    post = make_post(db, ws, sample_video)
    pub = schedule_now(db, post, live_youtube)
    with respx.mock(assert_all_called=False) as m:  # any real call would fail: nothing routed
        assert publisher.execute(pub.id).result == "published"
        assert not m.calls
    assert reload(db, pub).dry_run is True


def test_idempotency_key_is_stable() -> None:
    a, b = uuid.uuid4(), uuid.uuid4()
    assert publisher.idempotency_key(a, b, 0) == publisher.idempotency_key(a, b, 0)
    assert publisher.idempotency_key(a, b, 0) != publisher.idempotency_key(a, b, 1)
