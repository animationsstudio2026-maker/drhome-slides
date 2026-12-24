from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import JSON, ForeignKey, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, EncryptedText, IdMixin, TimestampMixin


class SocialAccount(IdMixin, TimestampMixin, Base):
    """A connected YouTube channel / Instagram account / TikTok creator."""

    __tablename__ = "social_accounts"

    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), index=True
    )
    platform: Mapped[str] = mapped_column(String(16))
    external_id: Mapped[str] = mapped_column(String(128))
    handle: Mapped[str] = mapped_column(String(255))
    display_name: Mapped[str | None]
    avatar_url: Mapped[str | None] = mapped_column(String(1024))
    timezone: Mapped[str | None] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16), default="active")
    status_reason: Mapped[str | None] = mapped_column(String(500))
    mode: Mapped[str] = mapped_column(String(16), default="dry_run")
    is_demo: Mapped[bool] = mapped_column(default=False)  # created without OAuth (dry-run only)
    access_token: Mapped[str | None] = mapped_column(EncryptedText)
    refresh_token: Mapped[str | None] = mapped_column(EncryptedText)
    access_expires_at: Mapped[datetime | None]
    refresh_expires_at: Mapped[datetime | None]
    scopes: Mapped[list[str]] = mapped_column(JSON, default=list)
    quota_scope_key: Mapped[str | None] = mapped_column(String(128))
    platform_meta: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    autopilot_settings: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    daily_minimum: Mapped[int] = mapped_column(default=3)
    warn_above: Mapped[int] = mapped_column(default=5)
    connected_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    last_refreshed_at: Mapped[datetime | None]

    __table_args__ = (
        UniqueConstraint(
            "workspace_id", "platform", "external_id", name="uq_social_accounts_ws_platform_ext"
        ),
    )


class OAuthState(IdMixin, TimestampMixin, Base):
    """One pending OAuth authorization (state + PKCE verifier), single use, short-lived."""

    __tablename__ = "oauth_states"

    state_hash: Mapped[str] = mapped_column(String(64), unique=True)
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    platform: Mapped[str] = mapped_column(String(16))
    code_verifier: Mapped[str] = mapped_column(EncryptedText)
    scopes: Mapped[list[str]] = mapped_column(JSON, default=list)
    reconnect_account_id: Mapped[uuid.UUID | None]
    expires_at: Mapped[datetime]
    used_at: Mapped[datetime | None]
