from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import JSON, Float, ForeignKey, Index, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.timeutil import utcnow
from app.db.base import Base, IdMixin, TimestampMixin


class Queue(IdMixin, TimestampMixin, Base):
    """Weekly slots for a set of accounts. Items take the next open slot per account."""

    __tablename__ = "queues"

    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(120))
    timezone: Mapped[str | None] = mapped_column(String(64))  # None -> workspace time zone
    paused: Mapped[bool] = mapped_column(default=False)
    is_default: Mapped[bool] = mapped_column(default=False)
    # {"youtube": 30, "instagram": 15, "<account uuid>": 5}: account keys win over platform keys.
    offsets: Mapped[dict[str, int]] = mapped_column(JSON, default=dict)

    slots: Mapped[list[QueueSlot]] = relationship(
        cascade="all, delete-orphan", order_by="(QueueSlot.weekday, QueueSlot.local_time)"
    )
    targets: Mapped[list[QueueTarget]] = relationship(cascade="all, delete-orphan")

    __table_args__ = (UniqueConstraint("workspace_id", "name", name="uq_queues_ws_name"),)


class QueueSlot(IdMixin, Base):
    __tablename__ = "queue_slots"

    queue_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("queues.id", ondelete="CASCADE"), index=True
    )
    weekday: Mapped[int]  # Monday=0 .. Sunday=6
    local_time: Mapped[str] = mapped_column(String(5))  # "HH:MM"

    __table_args__ = (UniqueConstraint("queue_id", "weekday", "local_time", name="uq_queue_slots"),)


class QueueTarget(IdMixin, Base):
    __tablename__ = "queue_targets"

    queue_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("queues.id", ondelete="CASCADE"), index=True
    )
    social_account_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("social_accounts.id", ondelete="CASCADE"), index=True
    )

    __table_args__ = (UniqueConstraint("queue_id", "social_account_id", name="uq_queue_targets"),)


class QueueItem(IdMixin, TimestampMixin, Base):
    """A post waiting in a queue. Its publications carry queue_item_id."""

    __tablename__ = "queue_items"

    queue_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("queues.id", ondelete="CASCADE"), index=True
    )
    post_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("posts.id", ondelete="CASCADE"), index=True
    )
    position: Mapped[float] = mapped_column(Float)
    batch_id: Mapped[str | None] = mapped_column(String(40), index=True)

    __table_args__ = (UniqueConstraint("queue_id", "post_id", name="uq_queue_items"),)


class QuotaBucket(IdMixin, TimestampMixin, Base):
    """Units used/reserved in one platform quota window (e.g. a Google Cloud project's day)."""

    __tablename__ = "quota_buckets"

    scope_key: Mapped[str] = mapped_column(String(200))  # e.g. youtube:<oauth client id>
    bucket: Mapped[str] = mapped_column(String(64))  # e.g. uploads, units
    window_start: Mapped[datetime]
    window_end: Mapped[datetime]
    limit: Mapped[int]
    used: Mapped[int] = mapped_column(default=0)
    reserved: Mapped[int] = mapped_column(default=0)
    exhausted_until: Mapped[datetime | None]  # set when the platform says the quota is gone

    __table_args__ = (
        UniqueConstraint("scope_key", "bucket", "window_start", name="uq_quota_bucket_window"),
    )


class QuotaLedger(IdMixin, Base):
    __tablename__ = "quota_ledger"

    bucket_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("quota_buckets.id", ondelete="CASCADE"), index=True
    )
    publication_id: Mapped[uuid.UUID | None] = mapped_column(index=True)
    kind: Mapped[str] = mapped_column(String(16))  # reserve | commit | release | exhausted
    units: Mapped[int]
    at: Mapped[datetime] = mapped_column(default=utcnow)
    meta: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)

    __table_args__ = (Index("ix_quota_ledger_pub_kind", "publication_id", "kind"),)
