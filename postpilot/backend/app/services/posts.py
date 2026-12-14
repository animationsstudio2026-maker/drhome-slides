"""Posts and their per-platform variants. Status is derived from the post's publications."""

from __future__ import annotations

import re
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.core.errors import Problem
from app.core.timeutil import utcnow
from app.db.models import (
    MediaAsset,
    MediaStatus,
    Post,
    PostMedia,
    PostStatus,
    PostVariant,
    Publication,
    PubState,
    Workspace,
)
from app.services import audit

PLATFORMS = ("youtube", "instagram", "tiktok")

# Text limits per platform (checked at write time; adapters re-check before sending).
LIMITS: dict[str, dict[str, int]] = {
    "youtube": {"title": 100, "caption": 5000, "hashtags": 15},
    "instagram": {"caption": 2200, "hashtags": 30, "mentions": 20},
    "tiktok": {"caption": 2200},
}
_HASHTAG = re.compile(r"(?<!\w)#(\w+)", re.UNICODE)


@dataclass
class VariantIn:
    title: str | None = None
    caption: str = ""
    hashtags: list[str] = field(default_factory=list)
    first_comment: str | None = None
    options: dict[str, Any] = field(default_factory=dict)
    social_account_id: uuid.UUID | None = None

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> VariantIn:
        acct = d.get("social_account_id") or d.get("account_id")
        return cls(
            title=d.get("title"),
            caption=d.get("caption") or "",
            hashtags=[normalize_tag(t) for t in d.get("hashtags") or [] if normalize_tag(t)],
            first_comment=d.get("first_comment"),
            options=dict(d.get("options") or {}),
            social_account_id=uuid.UUID(str(acct)) if acct else None,
        )


def normalize_tag(t: str) -> str:
    return str(t).strip().lstrip("#").replace(" ", "")


def render_caption(caption: str, hashtags: list[str]) -> str:
    """Caption text as sent to the platform: hashtags appended unless already present."""
    present = {m.lower() for m in _HASHTAG.findall(caption)}
    extra = [f"#{t}" for t in hashtags if t.lower() not in present]
    if not extra:
        return caption
    sep = "\n\n" if caption and "\n" not in caption[-2:] else ""
    return f"{caption}{sep}{' '.join(extra)}".strip()


def validate_variant(platform: str, v: VariantIn) -> list[str]:
    """Raise 422 for hard limit violations; return soft warnings."""
    lim = LIMITS.get(platform, {})
    errors: list[str] = []
    warnings: list[str] = []
    text = render_caption(v.caption, v.hashtags)
    if "title" in lim and v.title and len(v.title) > lim["title"]:
        errors.append(f"{platform} title is {len(v.title)} characters (max {lim['title']})")
    if "caption" in lim and len(text) > lim["caption"]:
        errors.append(f"{platform} caption is {len(text)} characters (max {lim['caption']})")
    tags = {t.lower() for t in _HASHTAG.findall(text)}
    if "hashtags" in lim and len(tags) > lim["hashtags"]:
        if platform == "youtube":
            warnings.append("YouTube ignores all hashtags when there are more than 15")
        else:
            errors.append(f"{platform} allows {lim['hashtags']} hashtags (got {len(tags)})")
    if platform == "youtube" and not (v.title or v.caption):
        warnings.append("No title: the first caption line will be used")
    if errors:
        raise Problem(422, "variant_invalid", "; ".join(errors), errors=errors)
    return warnings


def _uuid(v: uuid.UUID | str, what: str) -> uuid.UUID:
    try:
        return v if isinstance(v, uuid.UUID) else uuid.UUID(str(v))
    except ValueError:
        raise Problem(404, "not_found", f"{what} not found") from None


def get_post(db: Session, ws_id: uuid.UUID, post_id: uuid.UUID | str) -> Post:
    pid = _uuid(post_id, "Post")
    post = db.scalar(
        select(Post)
        .where(Post.id == pid)
        .options(
            selectinload(Post.media).selectinload(PostMedia.asset), selectinload(Post.variants)
        )
    )
    if not post or post.workspace_id != ws_id:
        raise Problem(404, "not_found", "Post not found")
    return post


def create_post(
    db: Session,
    ws: Workspace,
    actor: audit.Actor,
    *,
    media_ids: list[uuid.UUID | str],
    variants: Mapping[str, Mapping[str, Any] | VariantIn] | None = None,
    title_internal: str | None = None,
    tags: list[str] | None = None,
    source: str = "ui",
    created_by: uuid.UUID | None = None,
    batch_id: str | None = None,
    approve: bool | None = None,
) -> tuple[Post, list[str]]:
    if not media_ids:
        raise Problem(422, "media_required", "A post needs at least one media item")
    assets: list[MediaAsset] = []
    for mid in media_ids:
        a = db.get(MediaAsset, _uuid(mid, "Media"))
        if not a or a.workspace_id != ws.id:
            raise Problem(404, "not_found", f"Media {mid} not found")
        if a.status == MediaStatus.FAILED:
            raise Problem(422, "media_failed", f"Media {mid} failed processing: {a.error}")
        if a.status == "purged":
            raise Problem(
                410,
                "media_purged",
                f"Media {mid} was deleted by media retention",
                hint="Upload the file again.",
            )
        assets.append(a)
    kinds = {a.kind for a in assets}
    if "audio" in kinds:
        raise Problem(
            422,
            "audio_not_postable",
            "Audio files can't be posted on their own",
            hint="Use the audio as a slideshow soundtrack (youtube options.audio_media_id).",
        )
    if "video" in kinds and len(assets) > 1:
        raise Problem(422, "one_video_per_post", "A video post has exactly one video")
    kind = "video" if "video" in kinds else "carousel"
    post = Post(
        workspace_id=ws.id,
        kind=kind,
        title_internal=title_internal or assets[0].filename,
        tags=tags or [],
        source=source,
        created_by=created_by,
        batch_id=batch_id,
    )
    db.add(post)
    db.flush()
    for i, a in enumerate(assets):
        db.add(PostMedia(post_id=post.id, asset_id=a.id, position=i))
    warnings = set_variants(db, post, variants or {}, actor, record=False)
    auto = not ws.approval_required if approve is None else approve
    if auto:
        post.approved_at = utcnow()
        post.approved_by = created_by
    refresh_status(db, post)
    audit.record(
        db,
        actor,
        "post.created",
        workspace_id=ws.id,
        entity_type="post",
        entity_id=str(post.id),
        after={
            "kind": kind,
            "media": [str(a.id) for a in assets],
            "platforms": sorted((variants or {}).keys()),
            "approved": auto,
            "batch_id": batch_id,
        },
    )
    db.commit()
    if not auto:
        from app.services import notify

        notify.fanout(
            db,
            ws,
            "post_needs_approval",
            f"Waiting for approval: {post.title_internal or 'new post'}",
            "Approve or reject it in Approvals.",
            {"post_id": str(post.id)},
        )
    return post, warnings


def set_variants(
    db: Session,
    post: Post,
    variants: Mapping[str, Mapping[str, Any] | VariantIn],
    actor: audit.Actor,
    *,
    record: bool = True,
) -> list[str]:
    warnings: list[str] = []
    existing = {(v.platform, v.social_account_id): v for v in post.variants}
    changed: dict[str, Any] = {}
    for platform, raw in variants.items():
        if platform not in PLATFORMS:
            raise Problem(422, "unknown_platform", f"Unknown platform '{platform}'")
        v = raw if isinstance(raw, VariantIn) else VariantIn.from_dict(dict(raw))
        warnings += [f"{platform}: {w}" for w in validate_variant(platform, v)]
        row = existing.get((platform, v.social_account_id))
        if row is None:
            row = PostVariant(
                post_id=post.id, platform=platform, social_account_id=v.social_account_id
            )
            db.add(row)
            post.variants.append(row)
        row.title = v.title
        row.caption = v.caption
        row.hashtags = v.hashtags
        row.first_comment = v.first_comment
        row.options = v.options
        changed[platform] = {"title": v.title, "caption": v.caption[:80]}
    if record and changed:
        audit.record(
            db,
            actor,
            "post.variants_set",
            workspace_id=post.workspace_id,
            entity_type="post",
            entity_id=str(post.id),
            after=changed,
        )
    return warnings


def variant_for(post: Post, platform: str, account_id: uuid.UUID) -> PostVariant | None:
    by_acct = None
    by_platform = None
    for v in post.variants:
        if v.platform != platform:
            continue
        if v.social_account_id == account_id:
            by_acct = v
        elif v.social_account_id is None:
            by_platform = v
    return by_acct or by_platform


def approve(db: Session, post: Post, actor: audit.Actor, user_id: uuid.UUID | None) -> Post:
    if post.approved_at:
        return post
    post.approved_at = utcnow()
    post.approved_by = user_id
    post.rejected_reason = None
    refresh_status(db, post)
    audit.record(
        db,
        actor,
        "post.approved",
        workspace_id=post.workspace_id,
        entity_type="post",
        entity_id=str(post.id),
    )
    db.commit()
    return post


def reject(db: Session, post: Post, actor: audit.Actor, reason: str) -> Post:
    """Send a post back: unapproved, with a reason; anything scheduled for it is cancelled."""
    from app.db.models import ACTIVE_PUB_STATES, Publication

    if post.status in (PostStatus.PUBLISHED, PostStatus.PUBLISHING):
        raise Problem(409, "already_out", "This post is already publishing or published")
    post.approved_at = None
    post.approved_by = None
    post.rejected_reason = reason[:500] or "Rejected"
    cancelled = 0
    for pub in db.scalars(
        select(Publication).where(
            Publication.post_id == post.id, Publication.state.in_(ACTIVE_PUB_STATES)
        )
    ):
        if pub.state == PubState.PUBLISHING:
            continue
        pub.state = PubState.CANCELED
        pub.state_reason = "post rejected"
        cancelled += 1
    refresh_status(db, post)
    audit.record(
        db,
        actor,
        "post.rejected",
        workspace_id=post.workspace_id,
        entity_type="post",
        entity_id=str(post.id),
        after={"reason": post.rejected_reason, "cancelled": cancelled},
    )
    db.commit()
    return post


def derive_status(post: Post, states: list[str]) -> PostStatus:
    if not states:
        return PostStatus.APPROVED if post.approved_at else PostStatus.DRAFT
    s = set(states)
    if PubState.PUBLISHING in s:
        return PostStatus.PUBLISHING
    live = s & {PubState.SCHEDULED, PubState.RETRY_WAIT, PubState.DEFERRED, PubState.PAUSED}
    if live:
        return PostStatus.SCHEDULED
    if PubState.FAILED in s:
        return PostStatus.FAILED
    if PubState.PUBLISHED in s:
        return PostStatus.PUBLISHED
    return PostStatus.APPROVED if post.approved_at else PostStatus.DRAFT  # canceled/skipped only


def refresh_status(db: Session, post: Post) -> PostStatus:
    db.flush()
    states = list(db.scalars(select(Publication.state).where(Publication.post_id == post.id)))
    st = derive_status(post, states)
    post.status = st
    return st


def list_posts(
    db: Session,
    ws_id: uuid.UUID,
    *,
    status: str | None = None,
    limit: int = 50,
    before: uuid.UUID | None = None,
) -> list[Post]:
    q = (
        select(Post)
        .where(Post.workspace_id == ws_id)
        .options(
            selectinload(Post.media).selectinload(PostMedia.asset), selectinload(Post.variants)
        )
        .order_by(Post.id.desc())
        .limit(limit)
    )
    if status:
        q = q.where(Post.status == status)
    if before:
        q = q.where(Post.id < before)
    return list(db.scalars(q))


def delete_post(db: Session, post: Post, actor: audit.Actor) -> None:
    busy = db.scalar(
        select(Publication.id)
        .where(Publication.post_id == post.id, Publication.state == PubState.PUBLISHING)
        .limit(1)
    )
    if busy:
        raise Problem(
            409, "post_publishing", "This post is publishing right now; try again shortly"
        )
    published = db.scalar(
        select(Publication.id)
        .where(Publication.post_id == post.id, Publication.state == PubState.PUBLISHED)
        .limit(1)
    )
    if published:
        raise Problem(
            409,
            "post_published",
            "Published posts are kept for history",
            hint="Delete it on the platform if needed; PostPilot keeps the record.",
        )
    audit.record(
        db,
        actor,
        "post.deleted",
        workspace_id=post.workspace_id,
        entity_type="post",
        entity_id=str(post.id),
        before={"title": post.title_internal},
    )
    db.delete(post)
    db.commit()
