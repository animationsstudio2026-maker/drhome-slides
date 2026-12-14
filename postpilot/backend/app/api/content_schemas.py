"""Schemas for accounts, media, posts and publications (stage 2+)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, computed_field

from app.core.timeutil import ensure_utc
from app.db.models import MediaAsset, Post, Publication, SocialAccount
from app.storage import sign


class ORM(BaseModel):
    model_config = ConfigDict(from_attributes=True)


# --- accounts -------------------------------------------------------------------------------------
class ConnectIn(BaseModel):
    features: list[Literal["first_comment"]] = Field(default_factory=list)
    demo: bool | None = None
    reconnect_account_id: uuid.UUID | None = None


class AccountOut(ORM):
    id: uuid.UUID
    platform: str
    handle: str
    display_name: str | None
    avatar_url: str | None
    status: str
    status_reason: str | None
    mode: str
    is_demo: bool
    dry_run: bool = True
    scopes: list[str]
    timezone: str | None
    daily_minimum: int
    warn_above: int
    access_expires_at: datetime | None
    platform_meta: dict[str, Any]
    created_at: datetime

    @classmethod
    def of(cls, a: SocialAccount) -> AccountOut:
        from app.services.accounts import is_dry_run

        out = cls.model_validate(a)
        out.dry_run = is_dry_run(a)
        return out


class ConnectOut(BaseModel):
    authorization_url: str | None = None
    account: AccountOut | None = None


class TikTokSettings(BaseModel):
    """What TikTok requires the user to choose for Direct Post (no defaults allowed)."""

    privacy_level: Literal[
        "PUBLIC_TO_EVERYONE", "MUTUAL_FOLLOW_FRIENDS", "FOLLOWER_OF_CREATOR", "SELF_ONLY"
    ]
    allow_comment: bool = False
    allow_duet: bool = False
    allow_stitch: bool = False
    disclose_commercial: bool = False
    brand_organic: bool = False  # "Your brand": promotional content
    brand_content: bool = False  # "Branded content": paid partnership
    ai_generated: bool = False
    auto_add_music: bool = True  # photo posts
    music_consent: bool = Field(description="Agreed to TikTok's Music Usage Confirmation")


class AccountPatch(BaseModel):
    mode: Literal["dry_run", "live", "inbox"] | None = None
    tiktok_settings: TikTokSettings | None = None
    paused: bool | None = None
    timezone: str | None = None
    daily_minimum: int | None = Field(default=None, ge=0, le=100)
    warn_above: int | None = Field(default=None, ge=1, le=100)


# --- media ----------------------------------------------------------------------------------------
class MediaOut(ORM):
    id: uuid.UUID
    kind: str
    status: str
    filename: str | None
    mime: str | None
    size: int | None
    duration_ms: int | None
    width: int | None
    height: int | None
    fps: float | None
    sha256: str | None
    error: str | None
    created_at: datetime
    url: str | None = None
    thumbnail_url: str | None = None
    duplicate_of: str | None = None

    @classmethod
    def of(cls, a: MediaAsset, duplicate_of: str | None = None) -> MediaOut:
        out = cls.model_validate(a)
        out.url = f"/api/v1/media/{a.id}/file?{sign(a.storage_key)}"
        if a.thumbnail_key:
            out.thumbnail_url = f"/api/v1/files/{a.thumbnail_key}?{sign(a.thumbnail_key)}"
        out.duplicate_of = duplicate_of
        return out


class ImportPathIn(BaseModel):
    path: str


# --- posts ----------------------------------------------------------------------------------------
class VariantBody(BaseModel):
    title: str | None = Field(default=None, max_length=300)
    caption: str = Field(default="", max_length=10000)
    hashtags: list[str] = Field(default_factory=list, max_length=60)
    first_comment: str | None = Field(default=None, max_length=10000)
    options: dict[str, Any] = Field(default_factory=dict)
    social_account_id: uuid.UUID | None = None


class VariantOut(ORM):
    platform: str
    social_account_id: uuid.UUID | None
    title: str | None
    caption: str
    hashtags: list[str]
    first_comment: str | None
    options: dict[str, Any]


class PostIn(BaseModel):
    media_ids: list[uuid.UUID] = Field(min_length=1, max_length=20)
    variants: dict[str, VariantBody] = Field(default_factory=dict)
    title_internal: str | None = Field(default=None, max_length=255)
    tags: list[str] = Field(default_factory=list)


class PostPatch(BaseModel):
    variants: dict[str, VariantBody] | None = None
    title_internal: str | None = Field(default=None, max_length=255)
    tags: list[str] | None = None


class PublishNowIn(BaseModel):
    account_ids: list[uuid.UUID] = Field(min_length=1)


class PublicationOut(ORM):
    id: uuid.UUID
    post_id: uuid.UUID
    social_account_id: uuid.UUID
    platform: str
    generation: int
    scheduled_at: datetime
    state: str
    state_reason: str | None
    phase: str | None
    attempt_count: int
    next_attempt_at: datetime | None
    remote_id: str | None
    remote_url: str | None
    published_at: datetime | None
    verified_at: datetime | None
    last_error_code: str | None
    last_error_message: str | None
    dry_run: bool
    warnings: list[str]
    batch_id: str | None
    queue_item_id: uuid.UUID | None = None
    updated_at: datetime

    @computed_field  # type: ignore[prop-decorator]
    @property
    def etag(self) -> str:
        """Send back as If-Match when rescheduling (optimistic concurrency)."""
        return f'"{int(ensure_utc(self.updated_at).timestamp() * 1000)}"'


class PostOut(ORM):
    id: uuid.UUID
    status: str
    kind: str
    title_internal: str | None
    tags: list[str]
    source: str
    approved_at: datetime | None
    batch_id: str | None
    created_at: datetime
    media: list[MediaOut] = Field(default_factory=list)
    variants: list[VariantOut] = Field(default_factory=list)
    publications: list[PublicationOut] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)

    @classmethod
    def of(
        cls, p: Post, pubs: list[Publication] | None = None, warnings: list[str] | None = None
    ) -> PostOut:
        return cls(
            id=p.id,
            status=p.status,
            kind=p.kind,
            title_internal=p.title_internal,
            tags=p.tags or [],
            source=p.source,
            approved_at=p.approved_at,
            batch_id=p.batch_id,
            created_at=p.created_at,
            media=[MediaOut.of(pm.asset) for pm in p.media],
            variants=[VariantOut.model_validate(v) for v in p.variants],
            publications=[PublicationOut.model_validate(x) for x in pubs or []],
            warnings=warnings or [],
        )


class AttemptOut(ORM):
    attempt_no: int
    started_at: datetime
    finished_at: datetime | None
    phase_reached: str | None
    outcome: str | None
    error_class: str | None
    error_code: str | None
    error_detail: str | None
    http_status: int | None
    platform_request_id: str | None


class PublicationAction(BaseModel):
    action: Literal["cancel", "pause", "resume", "retry", "skip"]
