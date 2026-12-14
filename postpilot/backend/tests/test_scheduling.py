"""Queues, slots, preview/commit, reorder, reschedule, undo, coverage, missed slots, quotas."""

from __future__ import annotations

import threading
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest
import respx
import time_machine
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.timeutil import ensure_utc, utcnow
from app.db.models import Post, Publication, PubState, QuotaBucket, SocialAccount, Workspace
from app.notify import email as email_mod
from app.platforms.youtube import next_quota_reset
from app.services import accounts, media, posts, publisher, quotas, scheduling
from app.services.audit import Actor
from app.services.bootstrap import create_owner
from tests.conftest import SessionLocal

ACTOR = Actor.system("test")
LA = ZoneInfo("America/Los_Angeles")
# A Monday morning in Los Angeles, well before the first slot.
MONDAY = datetime(2027, 6, 7, 12, 0, tzinfo=UTC)  # 05:00 PDT


@pytest.fixture
def ws(db: Session) -> Workspace:
    _, ws = create_owner(db, "sched@example.com", "correct-horse-battery")
    return ws


@pytest.fixture
def three(db: Session, ws: Workspace) -> dict[str, SocialAccount]:
    return {
        p: accounts.create_demo_account(db, ws, p, ACTOR)
        for p in ("youtube", "instagram", "tiktok")
    }


def make_posts(db: Session, ws: Workspace, video: Path, n: int) -> list[Post]:
    with video.open("rb") as f:
        asset = media.ingest_stream(db, ws.id, f, "short.mp4", "video/mp4", ACTOR)
    out = []
    for i in range(n):
        post, _ = posts.create_post(
            db, ws, ACTOR, media_ids=[asset.id], variants={}, title_internal=f"Day {i + 1}"
        )
        out.append(post)
    db.commit()
    return out


def local(dt: datetime) -> str:
    return ensure_utc(dt).astimezone(LA).strftime("%a %H:%M")


def test_new_accounts_join_a_default_queue_with_3_slots_a_day(
    db: Session, ws: Workspace, three: dict[str, SocialAccount]
) -> None:
    q = scheduling.ensure_default_queue(db, ws)
    assert len(q.slots) == 21 and q.offsets == {"tiktok": 0, "instagram": 15, "youtube": 30}
    assert {a.platform for a in scheduling.queue_accounts(db, q)} == {
        "youtube",
        "instagram",
        "tiktok",
    }


@time_machine.travel(MONDAY, tick=False)
def test_queue_fills_next_slots_per_account_with_offsets(
    db: Session, ws: Workspace, three: dict[str, SocialAccount], sample_video: Path
) -> None:
    plist = make_posts(db, ws, sample_video, 4)
    q = scheduling.ensure_default_queue(db, ws)
    plan = scheduling.plan_queue(db, ws, plist, q)
    assert len(plan.assignments) == 12 and not plan.skipped
    tt = sorted(local(a.at) for a in plan.assignments if a.platform == "tiktok")
    yt = sorted(local(a.at) for a in plan.assignments if a.platform == "youtube")
    assert tt == ["Mon 07:30", "Mon 13:00", "Mon 18:30", "Tue 07:30"]
    assert yt == ["Mon 08:00", "Mon 13:30", "Mon 19:00", "Tue 08:00"]
    # Preview wrote nothing.
    assert db.scalar(select(Publication.id)) is None
    pubs = scheduling.commit(db, ws, plan, ACTOR, batch_id="b_test")
    db.commit()
    assert len(pubs) == 12 and {p.batch_id for p in pubs} == {"b_test"}
    assert all(p.queue_item_id for p in pubs)
    # More posts continue after the taken slots.
    more = make_posts(db, ws, sample_video, 1)
    plan2 = scheduling.plan_queue(db, ws, more, q)
    assert sorted(local(a.at) for a in plan2.assignments if a.platform == "tiktok") == ["Tue 13:00"]
    # The same post again is skipped, not double-booked.
    again = scheduling.plan_queue(db, ws, plist[:1], q)
    assert not again.assignments and "already scheduled" in again.skipped[0]["why"]


@time_machine.travel(MONDAY, tick=False)
def test_frequency_warning_above_warn_above(
    db: Session, ws: Workspace, three: dict[str, SocialAccount], sample_video: Path
) -> None:
    plist = make_posts(db, ws, sample_video, 6)
    at = MONDAY + timedelta(hours=4)
    plan = scheduling.plan_at(db, ws, plist, [three["tiktok"]], at)
    assert len(plan.assignments) == 6  # warned, never blocked
    assert any("above 5/day" in w for w in plan.warnings)


@time_machine.travel(MONDAY, tick=False)
def test_reorder_and_remove_recompute_slots(
    db: Session, ws: Workspace, three: dict[str, SocialAccount], sample_video: Path
) -> None:
    a, b, c = make_posts(db, ws, sample_video, 3)
    q = scheduling.ensure_default_queue(db, ws)
    tt = three["tiktok"]
    scheduling.commit(db, ws, scheduling.plan_queue(db, ws, [a, b, c], q, [tt]), ACTOR)
    db.commit()

    def times() -> dict[str, str]:
        db.expire_all()
        return {
            db.get(Post, p.post_id).title_internal: local(p.scheduled_at)  # type: ignore[union-attr]
            for p in db.scalars(select(Publication).where(Publication.state == PubState.SCHEDULED))
        }

    assert times() == {"Day 1": "Mon 07:30", "Day 2": "Mon 13:00", "Day 3": "Mon 18:30"}
    scheduling.reorder(db, ws, q, [c.id], ACTOR)
    db.commit()
    assert times() == {"Day 3": "Mon 07:30", "Day 1": "Mon 13:00", "Day 2": "Mon 18:30"}
    # A pinned (rescheduled) post stays put and its slot is skipped by the others.
    pub_c = db.scalar(select(Publication).where(Publication.post_id == c.id))
    assert pub_c is not None
    scheduling.reschedule(db, ws, pub_c, MONDAY + timedelta(hours=8), ACTOR)  # Mon 13:00 PDT
    scheduling.recompute_queue(db, ws, q)
    db.commit()
    assert times() == {"Day 1": "Mon 07:30", "Day 3": "Mon 13:00", "Day 2": "Mon 18:30"}


@time_machine.travel(MONDAY, tick=False)
def test_undo_batch_cancels_unstarted_only(
    db: Session, ws: Workspace, three: dict[str, SocialAccount], sample_video: Path
) -> None:
    plist = make_posts(db, ws, sample_video, 2)
    q = scheduling.ensure_default_queue(db, ws)
    pubs = scheduling.commit(db, ws, scheduling.plan_queue(db, ws, plist, q), ACTOR, batch_id="b_x")
    pubs[0].state = PubState.PUBLISHED
    db.commit()
    res = scheduling.undo_batch(db, ws, "b_x", ACTOR)
    db.commit()
    assert res == {"canceled": 5, "kept": 1}
    states = Counter(db.scalars(select(Publication.state)))
    assert states == {PubState.CANCELED: 5, PubState.PUBLISHED: 1}


@time_machine.travel(MONDAY, tick=False)
def test_coverage_fills_short_days_from_backlog_then_alerts(
    db: Session, ws: Workspace, three: dict[str, SocialAccount], sample_video: Path
) -> None:
    for p in ("youtube", "instagram"):  # only TikTok is active in this test
        three[p].status = "paused"
    db.commit()
    make_posts(db, ws, sample_video, 5)  # backlog: 5 approved, unscheduled posts
    email_mod.OUTBOX.clear()
    out = scheduling.check_coverage(db, ws)
    db.commit()
    assert out["filled"] == 5
    days = scheduling.coverage(db, ws, accounts=[three["tiktok"]])
    assert [d.planned for d in days[:3]] == [3, 2, 0]  # Mon full, Tue 2/3, Wed empty
    assert out["short"] == 6  # Tue..Sun for TikTok
    (mail,) = [m for m in email_mod.OUTBOX if "daily minimum" in m.subject]
    assert "Tue Jun 08: tiktok" in mail.body and "2/3" in mail.body
    # Deduped: the same shortfall doesn't email again within 24 h.
    scheduling.check_coverage(db, ws)
    assert len([m for m in email_mod.OUTBOX if "daily minimum" in m.subject]) == 1


def test_missed_slot_moves_queued_post_to_next_slot(
    db: Session, ws: Workspace, three: dict[str, SocialAccount], sample_video: Path
) -> None:
    (post,) = make_posts(db, ws, sample_video, 1)
    q = scheduling.ensure_default_queue(db, ws)
    with time_machine.travel(MONDAY, tick=False):
        pubs = scheduling.commit(
            db, ws, scheduling.plan_queue(db, ws, [post], q, [three["tiktok"]]), ACTOR
        )
        db.commit()
    assert local(pubs[0].scheduled_at) == "Mon 07:30"
    with time_machine.travel(MONDAY + timedelta(hours=5), tick=False):  # 10:00, 2.5 h late
        assert scheduling.handle_missed_slots(db) == 1
        db.commit()
    db.refresh(pubs[0])
    assert local(pubs[0].scheduled_at) == "Mon 13:00"
    assert "missed its slot" in (pubs[0].state_reason or "")


def test_missed_exact_time_posts_late_with_warning(
    db: Session, ws: Workspace, three: dict[str, SocialAccount], sample_video: Path
) -> None:
    (post,) = make_posts(db, ws, sample_video, 1)
    (pub,) = publisher.upsert_publications(
        db, post, [three["tiktok"]], utcnow() - timedelta(hours=3)
    )
    db.commit()
    scheduling.handle_missed_slots(db)
    assert "posted late: missed its time" in pub.warnings


# --- quotas ---------------------------------------------------------------------------------------
@pytest.fixture
def live_youtube(db: Session, ws: Workspace, monkeypatch: pytest.MonkeyPatch) -> SocialAccount:
    from app.core.config import get_settings

    monkeypatch.setenv("POSTPILOT_MODE", "live")
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "cid-123.apps.googleusercontent.com")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "secret")
    get_settings.cache_clear()
    acct = SocialAccount(
        workspace_id=ws.id,
        platform="youtube",
        external_id="UC1",
        handle="@real",
        mode="live",
        access_token="tok",
        refresh_token="refresh-1",
        access_expires_at=utcnow() + timedelta(hours=1),
        scopes=["https://www.googleapis.com/auth/youtube.upload"],
        quota_scope_key="youtube:project:cid",
    )
    db.add(acct)
    db.commit()
    return acct


def test_quota_used_up_defers_to_next_pacific_midnight_without_calling_youtube(
    db: Session, ws: Workspace, live_youtube: SocialAccount, sample_video: Path
) -> None:
    (post,) = make_posts(db, ws, sample_video, 1)
    (pub,) = publisher.upsert_publications(db, post, [live_youtube], utcnow())
    db.commit()
    w = scheduling.utcnow()
    for name, used in (("uploads", 100), ("units", 0)):
        b = quotas._bucket(db, "youtube:project:cid", "youtube", name, w)
        b.used = used
    db.commit()
    with respx.mock(assert_all_mocked=True, assert_all_called=False):  # any HTTP call would fail
        out = publisher.execute(pub.id)
    assert out.result == "deferred"
    db.expire_all()
    p = db.get(Publication, pub.id)
    assert p is not None and p.state == PubState.DEFERRED
    assert ensure_utc(p.next_attempt_at) == next_quota_reset()  # type: ignore[arg-type]
    assert "uploads quota (100/day)" in (p.state_reason or "")
    assert p.attempt_count == 0  # a deferral is not a failed attempt


def test_reserve_commit_release_and_platform_exhaustion(db: Session) -> None:
    import uuid

    pid1, pid2 = uuid.uuid4(), uuid.uuid4()
    assert quotas.reserve(db, "youtube", "yt:p", pid1) is None
    assert quotas.reserve(db, "youtube", "yt:p", pid1) is None  # idempotent while open
    quotas.settle(db, pid1, success=True)
    assert quotas.reserve(db, "youtube", "yt:p", pid2) is None
    quotas.settle(db, pid2, success=False)
    u = quotas.usage(db, "yt:p", "youtube")
    assert u["uploads"]["used"] == 1 and u["uploads"]["reserved"] == 0
    until = next_quota_reset()
    quotas.mark_exhausted(db, "youtube", "yt:p", until)
    short = quotas.reserve(db, "youtube", "yt:p", uuid.uuid4())
    assert short is not None and short.retry_at == until
    # Untracked platforms and demo scopes are never limited by us.
    assert quotas.reserve(db, "tiktok", "tt:x", uuid.uuid4()) is None


def test_quota_exceeded_from_youtube_marks_bucket_exhausted(
    db: Session, ws: Workspace, live_youtube: SocialAccount, sample_video: Path
) -> None:
    from app.platforms.youtube import UPLOAD_URL

    (post,) = make_posts(db, ws, sample_video, 1)
    (pub,) = publisher.upsert_publications(db, post, [live_youtube], utcnow())
    db.commit()
    body = {"error": {"code": 403, "errors": [{"reason": "quotaExceeded"}], "message": "q"}}
    with respx.mock(assert_all_called=False) as m:
        m.post(url__startswith=UPLOAD_URL).respond(403, json=body)
        assert publisher.execute(pub.id).result == "deferred"
    b = db.scalar(select(QuotaBucket).where(QuotaBucket.bucket == "units"))
    assert b is not None and ensure_utc(b.exhausted_until) == next_quota_reset()  # type: ignore[arg-type]
    assert b.reserved == 0  # the reservation was released


# --- concurrency -----------------------------------------------------------------------------------
@pytest.mark.pg
def test_claim_is_exclusive_across_threads(
    db: Session, ws: Workspace, three: dict[str, SocialAccount], sample_video: Path
) -> None:
    plist = make_posts(db, ws, sample_video, 20)
    pubs = [publisher.upsert_publications(db, p, [three["tiktok"]], utcnow())[0] for p in plist]
    db.commit()
    wins: Counter[Any] = Counter()
    lock = threading.Lock()

    def worker(n: int) -> None:
        with SessionLocal() as s:
            for p in pubs:
                if publisher.claim(s, p.id, f"w{n}"):
                    with lock:
                        wins[p.id] += 1

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(wins) == 20 and set(wins.values()) == {1}  # every row claimed exactly once
