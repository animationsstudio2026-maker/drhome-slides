"""AI captions, caption templates, hashtag groups, notification channels and approvals."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.deps import WorkspaceContext, require
from app.db.models import CaptionTemplate, HashtagGroup, NotificationChannel, Post, PostStatus
from app.db.session import get_db
from app.permissions import Perm
from app.services import ai, library, notify, posts

router = APIRouter(tags=["automation"])
PlatformT = Literal["youtube", "instagram", "tiktok"]


# --- AI captions ---------------------------------------------------------------------------------
class AiIn(BaseModel):
    platforms: list[PlatformT] | None = None
    instructions: str | None = Field(None, max_length=2000)
    save: bool = True


@router.get("/ai/status")
def ai_status(ctx: WorkspaceContext = Depends(require(Perm.CONTENT_READ))) -> dict[str, Any]:
    return {"configured": ai.configured(), "auto": ai.auto_enabled(ctx.workspace)}


class AiMediaIn(BaseModel):
    media_ids: list[uuid.UUID] = Field(..., min_length=1, max_length=20)
    title: str | None = Field(None, max_length=255)
    platforms: list[PlatformT] | None = None
    instructions: str | None = Field(None, max_length=2000)


@router.post("/ai/captions")
def ai_for_media(
    body: AiMediaIn,
    ctx: WorkspaceContext = Depends(require(Perm.CONTENT_WRITE)),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Captions for uploaded media before it becomes a post (nothing is saved)."""
    captions = ai.for_media(
        db,
        ctx.workspace,
        list(body.media_ids),
        title=body.title,
        platforms=list(body.platforms) if body.platforms else None,
        instructions=body.instructions,
    )
    return {"captions": captions}


@router.post("/posts/{post_id}/captions/ai")
def ai_captions(
    post_id: uuid.UUID,
    body: AiIn | None = None,
    ctx: WorkspaceContext = Depends(require(Perm.CONTENT_WRITE)),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    body = body or AiIn()
    post = posts.get_post(db, ctx.workspace.id, post_id)
    captions = ai.generate(
        db,
        ctx.workspace,
        post,
        list(body.platforms) if body.platforms else None,
        instructions=body.instructions,
        actor=ctx.actor,
        save=body.save,
    )
    return {"captions": captions, "saved": body.save}


# --- library -------------------------------------------------------------------------------------
class TemplateIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    platform: PlatformT | None = None
    body: str = Field("", max_length=5000)
    first_comment: str | None = Field(None, max_length=2200)


class TemplateOut(TemplateIn):
    model_config = {"from_attributes": True}
    id: uuid.UUID


class GroupIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    tags: list[str] = Field(default_factory=list, max_length=60)


class GroupOut(GroupIn):
    model_config = {"from_attributes": True}
    id: uuid.UUID


@router.get("/caption-templates", response_model=list[TemplateOut])
def list_templates(
    ctx: WorkspaceContext = Depends(require(Perm.CONTENT_READ)), db: Session = Depends(get_db)
) -> list[CaptionTemplate]:
    return library.list_items(db, ctx.workspace, CaptionTemplate)


@router.post("/caption-templates", response_model=TemplateOut, status_code=201)
def create_template(
    body: TemplateIn,
    ctx: WorkspaceContext = Depends(require(Perm.CONTENT_WRITE)),
    db: Session = Depends(get_db),
) -> CaptionTemplate:
    return library.save(db, ctx.workspace, CaptionTemplate, body.model_dump(), ctx.actor)


@router.put("/caption-templates/{item_id}", response_model=TemplateOut)
def update_template(
    item_id: uuid.UUID,
    body: TemplateIn,
    ctx: WorkspaceContext = Depends(require(Perm.CONTENT_WRITE)),
    db: Session = Depends(get_db),
) -> CaptionTemplate:
    row = library.get_item(db, ctx.workspace, CaptionTemplate, item_id)
    return library.save(db, ctx.workspace, CaptionTemplate, body.model_dump(), ctx.actor, row)


@router.delete("/caption-templates/{item_id}", status_code=204)
def delete_template(
    item_id: uuid.UUID,
    ctx: WorkspaceContext = Depends(require(Perm.CONTENT_WRITE)),
    db: Session = Depends(get_db),
) -> Response:
    row = library.get_item(db, ctx.workspace, CaptionTemplate, item_id)
    library.delete(db, ctx.workspace, row, ctx.actor)
    return Response(status_code=204)


@router.get("/hashtag-groups", response_model=list[GroupOut])
def list_groups(
    ctx: WorkspaceContext = Depends(require(Perm.CONTENT_READ)), db: Session = Depends(get_db)
) -> list[HashtagGroup]:
    return library.list_items(db, ctx.workspace, HashtagGroup)


@router.post("/hashtag-groups", response_model=GroupOut, status_code=201)
def create_group(
    body: GroupIn,
    ctx: WorkspaceContext = Depends(require(Perm.CONTENT_WRITE)),
    db: Session = Depends(get_db),
) -> HashtagGroup:
    return library.save(db, ctx.workspace, HashtagGroup, body.model_dump(), ctx.actor)


@router.put("/hashtag-groups/{item_id}", response_model=GroupOut)
def update_group(
    item_id: uuid.UUID,
    body: GroupIn,
    ctx: WorkspaceContext = Depends(require(Perm.CONTENT_WRITE)),
    db: Session = Depends(get_db),
) -> HashtagGroup:
    row = library.get_item(db, ctx.workspace, HashtagGroup, item_id)
    return library.save(db, ctx.workspace, HashtagGroup, body.model_dump(), ctx.actor, row)


@router.delete("/hashtag-groups/{item_id}", status_code=204)
def delete_group(
    item_id: uuid.UUID,
    ctx: WorkspaceContext = Depends(require(Perm.CONTENT_WRITE)),
    db: Session = Depends(get_db),
) -> Response:
    row = library.get_item(db, ctx.workspace, HashtagGroup, item_id)
    library.delete(db, ctx.workspace, row, ctx.actor)
    return Response(status_code=204)


# --- notification channels -----------------------------------------------------------------------
class ChannelIn(BaseModel):
    kind: Literal["slack", "discord", "email", "webhook"]
    name: str = Field("", max_length=120)
    target: str = Field(..., max_length=2000)
    events: list[str] = Field(default_factory=list)


class ChannelPatch(BaseModel):
    name: str | None = Field(None, max_length=120)
    target: str | None = Field(None, max_length=2000)
    events: list[str] | None = None
    active: bool | None = None


class ChannelOut(BaseModel):
    id: uuid.UUID
    kind: str
    name: str
    target_hint: str
    events: list[str]
    active: bool
    last_sent_at: datetime | None
    last_error: str | None
    secret: str | None = None  # only right after creating a webhook

    @classmethod
    def of(cls, c: NotificationChannel, secret: str | None = None) -> ChannelOut:
        t = c.target
        hint = t if c.kind == "email" else (t[:32] + "…" if len(t) > 32 else t)
        return cls(
            id=c.id,
            kind=c.kind,
            name=c.name,
            target_hint=hint,
            events=list(c.events or []),
            active=c.active,
            last_sent_at=c.last_sent_at,
            last_error=c.last_error,
            secret=secret,
        )


@router.get("/notification-events")
def events(ctx: WorkspaceContext = Depends(require(Perm.WORKSPACE_READ))) -> dict[str, str]:
    return {k: v for k, v in notify.EVENTS.items() if k != "test"}


@router.get("/notification-channels", response_model=list[ChannelOut])
def list_channels(
    ctx: WorkspaceContext = Depends(require(Perm.SETTINGS_MANAGE)), db: Session = Depends(get_db)
) -> list[ChannelOut]:
    return [ChannelOut.of(c) for c in notify.list_channels(db, ctx.workspace)]


@router.post("/notification-channels", response_model=ChannelOut, status_code=201)
def create_channel(
    body: ChannelIn,
    ctx: WorkspaceContext = Depends(require(Perm.SETTINGS_MANAGE)),
    db: Session = Depends(get_db),
) -> ChannelOut:
    c, secret = notify.create_channel(
        db, ctx.workspace, body.kind, body.name, body.target, body.events, ctx.actor, ctx.user.id
    )
    return ChannelOut.of(c, secret)


@router.patch("/notification-channels/{cid}", response_model=ChannelOut)
def update_channel(
    cid: uuid.UUID,
    body: ChannelPatch,
    ctx: WorkspaceContext = Depends(require(Perm.SETTINGS_MANAGE)),
    db: Session = Depends(get_db),
) -> ChannelOut:
    c = notify.get_channel(db, ctx.workspace, cid)
    data = body.model_dump(exclude_unset=True)
    return ChannelOut.of(notify.update_channel(db, ctx.workspace, c, data, ctx.actor))


@router.delete("/notification-channels/{cid}", status_code=204)
def delete_channel(
    cid: uuid.UUID,
    ctx: WorkspaceContext = Depends(require(Perm.SETTINGS_MANAGE)),
    db: Session = Depends(get_db),
) -> Response:
    notify.delete_channel(db, ctx.workspace, notify.get_channel(db, ctx.workspace, cid), ctx.actor)
    return Response(status_code=204)


@router.post("/notification-channels/{cid}/test")
def test_channel(
    cid: uuid.UUID,
    ctx: WorkspaceContext = Depends(require(Perm.SETTINGS_MANAGE)),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return notify.test_send(db, ctx.workspace, notify.get_channel(db, ctx.workspace, cid))


# --- approvals -----------------------------------------------------------------------------------
class RejectIn(BaseModel):
    reason: str = Field("", max_length=500)


@router.get("/approvals")
def approvals(
    ctx: WorkspaceContext = Depends(require(Perm.CONTENT_READ)), db: Session = Depends(get_db)
) -> list[dict[str, Any]]:
    """Posts waiting for approval (drafts that aren't approved), newest first."""
    from sqlalchemy import select

    rows = db.scalars(
        select(Post)
        .where(
            Post.workspace_id == ctx.workspace.id,
            Post.approved_at.is_(None),
            Post.status == PostStatus.DRAFT,
        )
        .order_by(Post.created_at.desc())
        .limit(200)
    )
    return [
        {
            "id": str(p.id),
            "title": p.title_internal,
            "kind": p.kind,
            "created_at": p.created_at.isoformat(),
            "rejected_reason": p.rejected_reason,
            "ai_generated": p.ai_generated,
        }
        for p in rows
    ]


@router.post("/posts/{post_id}/reject")
def reject(
    post_id: uuid.UUID,
    body: RejectIn,
    ctx: WorkspaceContext = Depends(require(Perm.APPROVE)),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    post = posts.reject(db, posts.get_post(db, ctx.workspace.id, post_id), ctx.actor, body.reason)
    return {"id": str(post.id), "status": post.status, "rejected_reason": post.rejected_reason}


# --- migration from Buffer -----------------------------------------------------------------------
class BufferImportIn(BaseModel):
    source: Literal["api", "csv"]
    token: str | None = Field(None, max_length=500, description="Buffer access token (not stored)")
    csv: str | None = Field(None, max_length=5_000_000)
    platforms: list[PlatformT] | None = Field(None, description="CSV rows without a platform")
    preview: bool = True


@router.post("/import/buffer")
def import_buffer(
    body: BufferImportIn,
    ctx: WorkspaceContext = Depends(require(Perm.CONTENT_WRITE, Perm.SCHEDULE_WRITE)),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Bring queued posts over from Buffer (its API or a CSV). Preview first, then import."""
    from app.core.errors import Problem
    from app.services import buffer_import as bi

    skipped: list[str] = []
    if body.source == "api":
        if not body.token:
            raise Problem(422, "token_required", "Give your Buffer access token")
        items, skipped = bi.fetch_buffer(body.token)
    else:
        if not body.csv:
            raise Problem(422, "csv_required", "Paste or upload the CSV")
        items = bi.parse_csv(
            body.csv, ctx.workspace.timezone, list(body.platforms) if body.platforms else None
        )
    rep = bi.apply(db, ctx.workspace, items, ctx.actor, preview=body.preview, user_id=ctx.user.id)
    rep["unsupported_profiles"] = skipped
    rep["found"] = len(items)
    return rep
