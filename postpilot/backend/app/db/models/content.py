from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import JSON, BigInteger, ForeignKey, Index, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, IdMixin, TimestampMixin


class MediaAsset(IdMixin, TimestampMixin, Base):
    __tablename__ = "media_assets"

    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), index=True
    )
    kind: Mapped[str] = mapped_column(String(16))  # video | image
    status: Mapped[str] = mapped_column(String(16), default="uploaded")
    filename: Mapped[str | None]
    mime: Mapped[str | None] = mapped_column(String(100))
    storage_key: Mapped[str] = mapped_column(String(512))
    sha256: Mapped[str | None] = mapped_column(String(64), index=True)
    size: Mapped[int | None] = mapped_column(BigInteger)
    duration_ms: Mapped[int | None]
    width: Mapped[int | None]
    height: Mapped[int | None]
    fps: Mapped[float | None]
    probe: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    source: Mapped[str] = mapped_column(String(16), default="upload")
    source_ref: Mapped[str | None] = mapped_column(String(1024))
    error: Mapped[str | None] = mapped_column(String(1000))
    thumbnail_key: Mapped[str | None] = mapped_column(String(512))
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )


class Post(IdMixin, TimestampMixin, Base):
    __tablename__ = "posts"

    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), index=True
    )
    status: Mapped[str] = mapped_column(String(16), default="draft", index=True)
    kind: Mapped[str] = mapped_column(String(16), default="video")  # video | carousel
    title_internal: Mapped[str | None]
    tags: Mapped[list[str]] = mapped_column(JSON, default=list)
    campaign: Mapped[str | None] = mapped_column(String(120))
    evergreen_eligible: Mapped[bool] = mapped_column(default=False)
    source: Mapped[str] = mapped_column(String(16), default="ui")  # ui | api | agent | cli | watch
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    approved_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    approved_at: Mapped[datetime | None]
    ai_generated: Mapped[bool] = mapped_column(default=False)
    ai_status: Mapped[str | None] = mapped_column(String(16))  # None | done | failed | skipped
    rejected_reason: Mapped[str | None] = mapped_column(String(500))
    batch_id: Mapped[str | None] = mapped_column(String(40), index=True)

    media: Mapped[list[PostMedia]] = relationship(
        back_populates="post", cascade="all, delete-orphan", order_by="PostMedia.position"
    )
    variants: Mapped[list[PostVariant]] = relationship(
        back_populates="post", cascade="all, delete-orphan"
    )


class PostMedia(IdMixin, Base):
    __tablename__ = "post_media"

    post_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("posts.id", ondelete="CASCADE"), index=True
    )
    asset_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("media_assets.id", ondelete="RESTRICT"))
    position: Mapped[int] = mapped_column(default=0)

    post: Mapped[Post] = relationship(back_populates="media")
    asset: Mapped[MediaAsset] = relationship()


class PostVariant(IdMixin, TimestampMixin, Base):
    """Per-platform (optionally per-account) text and options for a post."""

    __tablename__ = "post_variants"

    post_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("posts.id", ondelete="CASCADE"), index=True
    )
    platform: Mapped[str] = mapped_column(String(16))
    social_account_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("social_accounts.id", ondelete="CASCADE")
    )
    title: Mapped[str | None] = mapped_column(String(300))
    caption: Mapped[str] = mapped_column(Text, default="")
    hashtags: Mapped[list[str]] = mapped_column(JSON, default=list)
    mentions: Mapped[list[str]] = mapped_column(JSON, default=list)
    first_comment: Mapped[str | None] = mapped_column(Text)
    options: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)

    post: Mapped[Post] = relationship(back_populates="variants")

    __table_args__ = (
        UniqueConstraint(
            "post_id", "platform", "social_account_id", name="uq_post_variants_post_platform_acct"
        ),
    )


class Publication(IdMixin, TimestampMixin, Base):
    """One post going to one account (one generation). The unit the engine publishes."""

    __tablename__ = "publications"

    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), index=True
    )
    post_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("posts.id", ondelete="CASCADE"), index=True
    )
    social_account_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("social_accounts.id", ondelete="CASCADE"), index=True
    )
    platform: Mapped[str] = mapped_column(String(16))
    generation: Mapped[int] = mapped_column(default=0)
    scheduled_at: Mapped[datetime]
    state: Mapped[str] = mapped_column(String(16), default="scheduled")
    state_reason: Mapped[str | None] = mapped_column(String(500))
    phase: Mapped[str | None] = mapped_column(String(32))
    checkpoint: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    idempotency_key: Mapped[str] = mapped_column(String(64), unique=True)
    attempt_count: Mapped[int] = mapped_column(default=0)
    next_attempt_at: Mapped[datetime | None]
    lease_owner: Mapped[str | None] = mapped_column(String(64))
    lease_expires_at: Mapped[datetime | None]
    remote_id: Mapped[str | None] = mapped_column(String(128))
    remote_url: Mapped[str | None] = mapped_column(String(1024))
    published_at: Mapped[datetime | None]
    verified_at: Mapped[datetime | None]
    last_error_code: Mapped[str | None] = mapped_column(String(100))
    last_error_message: Mapped[str | None] = mapped_column(String(2000))
    dry_run: Mapped[bool] = mapped_column(default=True)
    batch_id: Mapped[str | None] = mapped_column(String(40), index=True)
    queue_item_id: Mapped[uuid.UUID | None]
    warnings: Mapped[list[str]] = mapped_column(JSON, default=list)
    # Published, but verify / first comment still to do (a crash can land between them).
    needs_followup: Mapped[bool] = mapped_column(default=False, index=True)
    # Latest metrics reading (full history in post_metrics) and when to read them next.
    metrics: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    metrics_at: Mapped[datetime | None]
    metrics_next_at: Mapped[datetime | None] = mapped_column(index=True)
    recycled_from_id: Mapped[uuid.UUID | None]  # evergreen: the publication this repeats

    __table_args__ = (
        UniqueConstraint(
            "post_id", "social_account_id", "generation", name="uq_publications_post_acct_gen"
        ),
        Index("ix_publications_state_due", "state", "next_attempt_at"),
        Index("ix_publications_acct_sched", "social_account_id", "scheduled_at"),
    )


class PublishAttempt(IdMixin, Base):
    __tablename__ = "publish_attempts"

    publication_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("publications.id", ondelete="CASCADE"), index=True
    )
    attempt_no: Mapped[int]
    started_at: Mapped[datetime]
    finished_at: Mapped[datetime | None]
    worker: Mapped[str | None] = mapped_column(String(64))
    phase_reached: Mapped[str | None] = mapped_column(String(32))
    outcome: Mapped[str | None] = mapped_column(String(16))  # published|retry|deferred|failed|...
    error_class: Mapped[str | None] = mapped_column(String(32))
    error_code: Mapped[str | None] = mapped_column(String(100))
    error_detail: Mapped[str | None] = mapped_column(String(2000))
    http_status: Mapped[int | None]
    platform_request_id: Mapped[str | None] = mapped_column(String(128))
