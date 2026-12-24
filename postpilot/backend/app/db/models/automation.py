from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import JSON, ForeignKey, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, EncryptedText, IdMixin, TimestampMixin


class CaptionTemplate(IdMixin, TimestampMixin, Base):
    """Reusable caption text with {title} / {hashtags} placeholders (platform-specific or all)."""

    __tablename__ = "caption_templates"

    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(120))
    platform: Mapped[str | None] = mapped_column(String(16))  # None = any
    body: Mapped[str] = mapped_column(Text, default="")
    first_comment: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (UniqueConstraint("workspace_id", "name", name="uq_caption_templates_name"),)


class HashtagGroup(IdMixin, TimestampMixin, Base):
    __tablename__ = "hashtag_groups"

    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(120))
    tags: Mapped[list[str]] = mapped_column(JSON, default=list)

    __table_args__ = (UniqueConstraint("workspace_id", "name", name="uq_hashtag_groups_name"),)


class NotificationChannel(IdMixin, TimestampMixin, Base):
    """Where events go: Slack / Discord incoming webhooks, email, or a signed HTTP webhook."""

    __tablename__ = "notification_channels"

    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), index=True
    )
    kind: Mapped[str] = mapped_column(String(16))  # slack | discord | email | webhook
    name: Mapped[str] = mapped_column(String(120))
    target: Mapped[str] = mapped_column(EncryptedText)  # webhook URL or email address
    secret: Mapped[str | None] = mapped_column(EncryptedText)  # webhook signing secret
    events: Mapped[list[str]] = mapped_column(JSON, default=list)  # [] or ["*"] = everything
    active: Mapped[bool] = mapped_column(default=True)
    last_sent_at: Mapped[datetime | None]
    last_error: Mapped[str | None] = mapped_column(String(500))
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )


class OAuthClient(IdMixin, TimestampMixin, Base):
    """OAuth 2.1 clients (dynamic registration), e.g. claude.ai adding PostPilot as a connector."""

    __tablename__ = "oauth_clients"

    client_id: Mapped[str] = mapped_column(String(64), unique=True)
    name: Mapped[str] = mapped_column(String(200))
    redirect_uris: Mapped[list[str]] = mapped_column(JSON, default=list)
    meta: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)


class OAuthGrant(IdMixin, TimestampMixin, Base):
    """An authorization code, then the refresh token it became (both stored hashed)."""

    __tablename__ = "oauth_grants"

    client_id: Mapped[str] = mapped_column(String(64), index=True)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    scopes: Mapped[list[str]] = mapped_column(JSON, default=list)
    redirect_uri: Mapped[str] = mapped_column(String(1000))
    code_hash: Mapped[str | None] = mapped_column(String(64), unique=True)
    code_challenge: Mapped[str | None] = mapped_column(String(128))
    code_expires_at: Mapped[datetime | None]
    refresh_hash: Mapped[str | None] = mapped_column(String(64), unique=True)
    refresh_expires_at: Mapped[datetime | None]
    access_token_id: Mapped[uuid.UUID | None]
    revoked_at: Mapped[datetime | None]
