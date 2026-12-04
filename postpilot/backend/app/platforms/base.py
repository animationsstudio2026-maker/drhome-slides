"""Platform adapter interface shared by YouTube, Instagram, TikTok and the mock (PLAN.md 4.3)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any, Protocol


class Platform(StrEnum):
    YOUTUBE = "youtube"
    INSTAGRAM = "instagram"
    TIKTOK = "tiktok"


# --- typed errors drive the retry policy -------------------------------------------------------
class PlatformError(Exception):
    retryable = False

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        http_status: int | None = None,
        request_id: str | None = None,
        retry_at: datetime | None = None,
        detail: Any = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.http_status = http_status
        self.request_id = request_id
        self.retry_at = retry_at
        self.detail = detail


class TransientError(PlatformError):
    """5xx, timeouts, resets: retry with exponential backoff."""

    retryable = True


class RateLimitedError(PlatformError):
    """Quota/limit hit: defer to the next window (does not count as a failed attempt)."""

    retryable = True


class AuthError(PlatformError):
    """Token revoked/expired or scope missing: pause the account and ask for reconnect."""


class PermanentError(PlatformError):
    """Validation/policy rejection: do not retry automatically."""


# --- data ----------------------------------------------------------------------------------------
@dataclass
class TokenSet:
    access_token: str
    refresh_token: str | None = None
    access_expires_at: datetime | None = None
    refresh_expires_at: datetime | None = None
    scopes: list[str] = field(default_factory=list)
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class AccountInfo:
    external_id: str
    handle: str
    display_name: str | None = None
    avatar_url: str | None = None
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass
class Capabilities:
    video: bool = True
    carousel: bool = False
    first_comment: bool = False
    native_schedule: bool = False
    max_caption_chars: int = 2200
    max_title_chars: int | None = None
    max_hashtags: int | None = None


@dataclass
class MediaRef:
    """A rendition ready to send: a local path for direct uploads and/or a signed public URL."""

    kind: str  # "video" | "image"
    path: str | None = None
    url: str | None = None
    size: int | None = None
    mime: str = "video/mp4"
    duration_ms: int | None = None
    width: int | None = None
    height: int | None = None


@dataclass
class PublishContext:
    publication_id: str
    idempotency_key: str
    tokens: TokenSet
    account: AccountInfo
    media: list[MediaRef]
    title: str | None
    caption: str
    options: dict[str, Any]
    checkpoint: dict[str, Any]  # durable state from previous attempts (phase data)
    dry_run: bool = False


Checkpointer = Callable[[str, dict[str, Any]], None]
"""save(phase, data): persist progress to the DB *before* the next external call."""


@dataclass
class Preflight:
    ok: bool = True
    reason: str | None = None
    retry_at: datetime | None = None
    info: dict[str, Any] = field(default_factory=dict)


@dataclass
class PublishResult:
    remote_id: str
    url: str | None = None
    status: str = "published"  # published | processing
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass
class Verification:
    live: bool
    url: str | None = None
    status: str | None = None
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass
class MetricSnapshot:
    remote_id: str
    views: int | None = None
    likes: int | None = None
    comments: int | None = None
    shares: int | None = None
    saves: int | None = None
    watch_time_s: float | None = None
    avg_view_s: float | None = None
    reach: int | None = None
    raw: dict[str, Any] = field(default_factory=dict)


class PlatformAdapter(Protocol):
    platform: Platform
    capabilities: Capabilities

    def authorization_url(
        self, state: str, code_challenge: str, redirect_uri: str, scopes: list[str] | None = None
    ) -> str: ...
    def exchange_code(self, code: str, code_verifier: str, redirect_uri: str) -> TokenSet: ...
    def refresh(self, tokens: TokenSet) -> TokenSet: ...
    def account_info(self, tokens: TokenSet) -> AccountInfo: ...
    def preflight(self, ctx: PublishContext) -> Preflight: ...
    def publish(self, ctx: PublishContext, save: Checkpointer) -> PublishResult: ...
    def verify(self, ctx: PublishContext, remote_id: str) -> Verification: ...
    def delete(self, ctx: PublishContext, remote_id: str) -> None: ...
    def post_comment(self, ctx: PublishContext, remote_id: str, text: str) -> str | None: ...
    def fetch_metrics(self, tokens: TokenSet, remote_ids: list[str]) -> list[MetricSnapshot]: ...
