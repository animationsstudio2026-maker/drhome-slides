"""Media retention: files of long-finished posts are deleted; everything else is kept."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import update
from sqlalchemy.orm import Session

from app.core.errors import Problem
from app.core.timeutil import utcnow
from app.db.models import MediaAsset, Post, Publication, Workspace
from app.services import accounts, evergreen, media, posts, publisher, retention
from app.services.audit import Actor
from app.services.bootstrap import create_owner
from app.storage import get_storage

ACTOR = Actor.system("test")


@pytest.fixture
def ws(db: Session) -> Workspace:
    _, w = create_owner(db, "ret@example.com", "correct-horse-battery")
    return w


def published_post(
    db: Session, ws: Workspace, video: Path, days_ago: int
) -> tuple[Post, MediaAsset]:
    acct = accounts.list_accounts(db, ws.id)[0]
    with video.open("rb") as f:
        asset = media.ingest_stream(db, ws.id, f, "v.mp4", "video/mp4", ACTOR)
    post, _ = posts.create_post(
        db, ws, ACTOR, media_ids=[asset.id], variants={"youtube": {"title": "t", "caption": "c"}}
    )
    publisher.post_now(db, ws, post, [acct.id], ACTOR)
    db.execute(
        update(Publication)
        .where(Publication.post_id == post.id)
        .values(updated_at=utcnow() - timedelta(days=days_ago))
    )
    db.commit()
    return post, asset


def test_purges_only_old_finished_posts(db: Session, ws: Workspace, sample_video: Path) -> None:
    accounts.create_demo_account(db, ws, "youtube", ACTOR)
    old_post, old = published_post(db, ws, sample_video, 40)
    _, recent = published_post(db, ws, sample_video, 5)
    keep_post, kept = published_post(db, ws, sample_video, 40)
    keep_post.evergreen_eligible = True
    db.commit()
    st = get_storage()
    assert st.exists(old.storage_key)

    assert retention.purge(db, days=0)["assets"] == 0  # off by default
    out = retention.purge(db, days=30)
    assert out["posts"] == 1 and out["assets"] == 1 and out["files"] >= 1
    db.refresh(old)
    db.refresh(recent)
    db.refresh(kept)
    assert old.status == "purged" and not st.exists(old.storage_key)
    assert recent.status != "purged" and st.exists(recent.storage_key)
    assert kept.status != "purged"
    assert retention.purge(db, days=30)["assets"] == 0  # idempotent
    db.refresh(old_post)
    assert old_post.status == "published"  # the post and its links stay

    with pytest.raises(Problem) as ei:
        posts.create_post(db, ws, ACTOR, media_ids=[old.id])
    assert ei.value.code == "media_purged"


def test_evergreen_fill_keeps_everything(db: Session, ws: Workspace, sample_video: Path) -> None:
    accounts.create_demo_account(db, ws, "youtube", ACTOR)
    _, asset = published_post(db, ws, sample_video, 90)
    evergreen.set_fill(db, ws, True, ACTOR)
    assert retention.purge(db, days=30)["assets"] == 0
    db.refresh(asset)
    assert asset.status != "purged"
