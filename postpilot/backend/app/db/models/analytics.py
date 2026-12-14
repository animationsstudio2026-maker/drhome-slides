from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import JSON, BigInteger, ForeignKey, Index, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.timeutil import utcnow
from app.db.base import Base, IdMixin, TimestampMixin


class PostMetric(IdMixin, Base):
    """One metrics reading of one publication (synced at +1h, +24h, +7d, +30d, then weekly)."""

    __tablename__ = "post_metrics"

    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), index=True
    )
    publication_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("publications.id", ondelete="CASCADE"), index=True
    )
    social_account_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("social_accounts.id", ondelete="CASCADE")
    )
    platform: Mapped[str] = mapped_column(String(16))
    captured_at: Mapped[datetime] = mapped_column(default=utcnow)
    age_hours: Mapped[int] = mapped_column(default=0)
    views: Mapped[int | None] = mapped_column(BigInteger)
    likes: Mapped[int | None] = mapped_column(BigInteger)
    comments: Mapped[int | None] = mapped_column(BigInteger)
    shares: Mapped[int | None] = mapped_column(BigInteger)
    saves: Mapped[int | None] = mapped_column(BigInteger)
    reach: Mapped[int | None] = mapped_column(BigInteger)
    watch_time_s: Mapped[float | None]
    avg_view_s: Mapped[float | None]
    simulated: Mapped[bool] = mapped_column(default=False)
    raw: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)

    __table_args__ = (Index("ix_post_metrics_pub_captured", "publication_id", "captured_at"),)


class AccountSnapshot(IdMixin, Base):
    """Daily account totals (followers and what the platform reports), for trends."""

    __tablename__ = "account_snapshots"

    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), index=True
    )
    social_account_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("social_accounts.id", ondelete="CASCADE"), index=True
    )
    captured_at: Mapped[datetime] = mapped_column(default=utcnow)
    followers: Mapped[int | None] = mapped_column(BigInteger)
    total_views: Mapped[int | None] = mapped_column(BigInteger)
    posts: Mapped[int | None]
    simulated: Mapped[bool] = mapped_column(default=False)
    raw: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)


class EvergreenRule(IdMixin, TimestampMixin, Base):
    """Repost proven posts: top `min_percentile` by `metric` once mature, after a cooldown."""

    __tablename__ = "evergreen_rules"

    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(120))
    platforms: Mapped[list[str]] = mapped_column(JSON, default=list)  # [] = all
    metric: Mapped[str] = mapped_column(String(16), default="views")  # views | engagement
    min_percentile: Mapped[int] = mapped_column(default=80)
    maturity_days: Mapped[int] = mapped_column(default=14)
    cooldown_days: Mapped[int] = mapped_column(default=60)
    max_recycles: Mapped[int | None] = mapped_column(default=3)  # None = unlimited
    only_marked: Mapped[bool] = mapped_column(default=False)  # only posts marked evergreen
    active: Mapped[bool] = mapped_column(default=True)
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
