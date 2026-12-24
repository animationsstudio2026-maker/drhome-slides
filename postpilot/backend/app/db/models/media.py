"""Renditions (per-platform media made from an original) and watch folders."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import JSON, BigInteger, ForeignKey, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, IdMixin, TimestampMixin


class MediaRendition(IdMixin, TimestampMixin, Base):
    """A file derived from one or more originals for a platform profile; made once, then reused.

    `profile` is e.g. "video", "instagram.image", "tiktok.image", "slideshow", "thumbnail".
    `params_hash` covers every input (sources, settings, logo), so a change makes a new rendition.
    """

    __tablename__ = "media_renditions"
    __table_args__ = (UniqueConstraint("asset_id", "profile", "params_hash"),)

    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), index=True
    )
    asset_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("media_assets.id", ondelete="CASCADE"), index=True
    )
    profile: Mapped[str] = mapped_column(String(40))
    params_hash: Mapped[str] = mapped_column(String(64))
    params: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(16), default="ready")  # ready | failed
    storage_key: Mapped[str | None] = mapped_column(String(512))
    mime: Mapped[str | None] = mapped_column(String(100))
    size: Mapped[int | None] = mapped_column(BigInteger)
    width: Mapped[int | None]
    height: Mapped[int | None]
    duration_ms: Mapped[int | None]
    error: Mapped[str | None] = mapped_column(String(1000))


class WatchFolder(IdMixin, TimestampMixin, Base):
    """A server folder (under IMPORT_ROOTS) PostPilot imports from automatically.

    Each media file directly inside becomes a post; each sub-folder is a bundle (images or a video
    plus optional caption.txt / meta.json). With `auto_schedule`, new posts go into the queue.
    """

    __tablename__ = "watch_folders"
    __table_args__ = (UniqueConstraint("workspace_id", "path"),)

    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), index=True
    )
    path: Mapped[str] = mapped_column(String(1024))
    enabled: Mapped[bool] = mapped_column(default=True)
    auto_schedule: Mapped[bool] = mapped_column(default=True)
    queue_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("queues.id", ondelete="SET NULL"))
    account_ids: Mapped[list[str]] = mapped_column(JSON, default=list)  # empty: the queue's
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    last_scan_at: Mapped[datetime | None]
    last_error: Mapped[str | None] = mapped_column(String(1000))


class WatchedFile(IdMixin, TimestampMixin, Base):
    """One imported entry of a watch folder; (folder, name, fingerprint) is never imported twice."""

    __tablename__ = "watched_files"
    __table_args__ = (UniqueConstraint("folder_id", "name", "fingerprint"),)

    folder_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("watch_folders.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(512))
    fingerprint: Mapped[str] = mapped_column(String(64))  # size + mtime of the entry's files
    post_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("posts.id", ondelete="SET NULL"))
    status: Mapped[str] = mapped_column(String(16), default="imported")  # imported | failed
    error: Mapped[str | None] = mapped_column(String(1000))
