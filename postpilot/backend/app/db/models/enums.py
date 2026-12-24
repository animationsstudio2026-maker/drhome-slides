from __future__ import annotations

from enum import StrEnum


class Role(StrEnum):
    OWNER = "owner"
    EDITOR = "editor"
    APPROVER = "approver"
    VIEWER = "viewer"


class ActorType(StrEnum):
    USER = "user"
    SYSTEM = "system"
    API = "api"
    AGENT = "agent"


class TokenKind(StrEnum):
    PERSONAL = "personal"
    AGENT = "agent"


class OneTimePurpose(StrEnum):
    PASSWORD_RESET = "password_reset"  # noqa: S105 - enum label, not a secret
    TWO_FACTOR_CHALLENGE = "two_factor_challenge"


class AccountStatus(StrEnum):
    ACTIVE = "active"
    NEEDS_REAUTH = "needs_reauth"
    PAUSED = "paused"
    DISABLED = "disabled"


class AccountMode(StrEnum):
    DRY_RUN = "dry_run"
    LIVE = "live"
    INBOX = "inbox"  # TikTok: upload as a draft, finish in the app


class MediaStatus(StrEnum):
    UPLOADING = "uploading"
    UPLOADED = "uploaded"
    PROCESSING = "processing"
    READY = "ready"
    FAILED = "failed"


class PostStatus(StrEnum):
    """The six user-facing statuses (derived from the post's publications)."""

    DRAFT = "draft"
    APPROVED = "approved"
    SCHEDULED = "scheduled"
    PUBLISHING = "publishing"
    PUBLISHED = "published"
    FAILED = "failed"


class PubState(StrEnum):
    SCHEDULED = "scheduled"
    PUBLISHING = "publishing"
    RETRY_WAIT = "retry_wait"
    DEFERRED = "deferred"
    PAUSED = "paused"
    PUBLISHED = "published"
    FAILED = "failed"
    CANCELED = "canceled"
    SKIPPED = "skipped"


ACTIVE_PUB_STATES = frozenset(
    {
        PubState.SCHEDULED,
        PubState.PUBLISHING,
        PubState.RETRY_WAIT,
        PubState.DEFERRED,
        PubState.PAUSED,
    }
)
TERMINAL_PUB_STATES = frozenset(
    {PubState.PUBLISHED, PubState.FAILED, PubState.CANCELED, PubState.SKIPPED}
)
