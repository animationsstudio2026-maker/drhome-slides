"""Media retention: free disk/bucket space by deleting the files of posts that are done.

With MEDIA_RETENTION_DAYS > 0 (0 = keep everything, the default), once a day the files of a post
are deleted when every publication of it is finished (published, failed, canceled, skipped) and
the last one is older than the retention period. The post, its captions, links and analytics stay;
its media assets are marked `purged`. Kept regardless:
- media still used by another post that isn't finished,
- posts marked evergreen, and every post of a workspace with evergreen fill on (they may be
  reposted).
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.logging import get_logger
from app.core.timeutil import utcnow
from app.db.models import (
    ACTIVE_PUB_STATES,
    MediaAsset,
    MediaRendition,
    Post,
    PostMedia,
    Publication,
    Workspace,
)
from app.services import audit, evergreen
from app.storage import get_storage

log = get_logger(__name__)
PURGED = "purged"


def purge(db: Session, days: int | None = None, limit: int = 500) -> dict[str, Any]:
    days = get_settings().media_retention_days if days is None else days
    out: dict[str, Any] = {"posts": 0, "assets": 0, "files": 0, "bytes": 0}
    if days <= 0:
        return out
    cutoff = utcnow() - timedelta(days=days)
    active_posts = select(Publication.post_id).where(Publication.state.in_(ACTIVE_PUB_STATES))
    recent = (
        select(Publication.post_id)
        .group_by(Publication.post_id)
        .having(func.max(Publication.updated_at) >= cutoff)
    )
    keep_ws = [w.id for w in db.scalars(select(Workspace)) if evergreen.enabled(w)]
    q = (
        select(Post)
        .where(
            Post.id.in_(select(Publication.post_id)),
            Post.id.not_in(active_posts),
            Post.id.not_in(recent),
            Post.evergreen_eligible.is_(False),
        )
        .limit(limit)
    )
    if keep_ws:
        q = q.where(Post.workspace_id.not_in(keep_ws))
    st = get_storage()
    for post in db.scalars(q):
        assets = list(
            db.scalars(
                select(MediaAsset)
                .join(PostMedia, PostMedia.asset_id == MediaAsset.id)
                .where(PostMedia.post_id == post.id, MediaAsset.status != PURGED)
            )
        )
        if not assets:
            continue
        done = 0
        for a in assets:
            # Shared with a post that still needs it? Keep.
            other = db.scalar(
                select(func.count())
                .select_from(PostMedia)
                .join(Publication, Publication.post_id == PostMedia.post_id, isouter=True)
                .where(
                    PostMedia.asset_id == a.id,
                    PostMedia.post_id != post.id,
                    (Publication.state.in_(ACTIVE_PUB_STATES)) | (Publication.id.is_(None)),
                )
            )
            if other:
                continue
            keys = [a.storage_key, a.thumbnail_key]
            rends = list(db.scalars(select(MediaRendition).where(MediaRendition.asset_id == a.id)))
            keys += [r.storage_key for r in rends]
            for k in keys:
                if not k:
                    continue
                try:
                    st.delete(k)
                    out["files"] += 1
                except Exception as exc:  # a missing file is fine; log anything else
                    log.warning("retention.delete_failed", key=k, error=str(exc)[:200])
            for r in rends:
                db.delete(r)
            out["bytes"] += int(a.size or 0)
            a.status = PURGED
            a.thumbnail_key = None
            done += 1
        if done:
            out["posts"] += 1
            out["assets"] += done
            audit.record(
                db,
                audit.Actor.system("retention"),
                "media.purged",
                workspace_id=post.workspace_id,
                entity_type="post",
                entity_id=str(post.id),
                after={"assets": done, "days": days},
            )
        db.commit()
    if out["assets"]:
        log.info("retention.purged", **out)
    return out
