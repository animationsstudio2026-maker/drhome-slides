from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any

from sqlalchemy import JSON, ForeignKey, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, IdMixin, TimestampMixin

if TYPE_CHECKING:
    from app.db.models.user import User


class Workspace(IdMixin, TimestampMixin, Base):
    __tablename__ = "workspaces"

    name: Mapped[str] = mapped_column(String(120))
    slug: Mapped[str] = mapped_column(String(120), unique=True)
    timezone: Mapped[str] = mapped_column(String(64), default="America/Los_Angeles")
    approval_required: Mapped[bool] = mapped_column(default=False)
    kill_switch: Mapped[bool] = mapped_column(default=False)
    # daily_minimum / warn_above defaults per platform, low-runway days, etc.
    guardrails: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    brand_voice: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    # Media defaults: {"loudnorm": bool, "slide_seconds": float, "slideshow_audio": media id,
    # "watermark": {"media_id", "position", "opacity", "scale", "platforms": [...]}}
    media_settings: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    # {"weekly_summary": true, "evergreen_fill": false}
    analytics_settings: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)

    memberships: Mapped[list[Membership]] = relationship(
        back_populates="workspace", cascade="all, delete-orphan"
    )


class Membership(IdMixin, TimestampMixin, Base):
    __tablename__ = "memberships"

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), index=True
    )
    role: Mapped[str] = mapped_column(String(16))

    user: Mapped[User] = relationship(back_populates="memberships")
    workspace: Mapped[Workspace] = relationship(back_populates="memberships")

    __table_args__ = (UniqueConstraint("user_id", "workspace_id", name="uq_memberships_user_ws"),)
