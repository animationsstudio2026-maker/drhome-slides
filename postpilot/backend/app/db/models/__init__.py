"""Import every model so Alembic and create_all see the full metadata."""

from app.db.models.analytics import AccountSnapshot, EvergreenRule, PostMetric
from app.db.models.automation import (
    CaptionTemplate,
    HashtagGroup,
    NotificationChannel,
    OAuthClient,
    OAuthGrant,
)
from app.db.models.content import (
    MediaAsset,
    Post,
    PostMedia,
    PostVariant,
    Publication,
    PublishAttempt,
)
from app.db.models.enums import (
    ACTIVE_PUB_STATES,
    TERMINAL_PUB_STATES,
    AccountMode,
    AccountStatus,
    ActorType,
    MediaStatus,
    OneTimePurpose,
    PostStatus,
    PubState,
    Role,
    TokenKind,
)
from app.db.models.media import MediaRendition, WatchedFile, WatchFolder
from app.db.models.schedule import (
    Queue,
    QueueItem,
    QueueSlot,
    QueueTarget,
    QuotaBucket,
    QuotaLedger,
)
from app.db.models.social import OAuthState, SocialAccount
from app.db.models.system import ApiToken, AppState, AuditLog
from app.db.models.user import OneTimeToken, User, UserSession
from app.db.models.workspace import Membership, Workspace

__all__ = [
    "ACTIVE_PUB_STATES",
    "TERMINAL_PUB_STATES",
    "AccountMode",
    "AccountSnapshot",
    "AccountStatus",
    "ActorType",
    "ApiToken",
    "AppState",
    "AuditLog",
    "CaptionTemplate",
    "EvergreenRule",
    "HashtagGroup",
    "MediaAsset",
    "MediaRendition",
    "MediaStatus",
    "Membership",
    "NotificationChannel",
    "OAuthClient",
    "OAuthGrant",
    "OAuthState",
    "OneTimePurpose",
    "OneTimeToken",
    "Post",
    "PostMedia",
    "PostMetric",
    "PostStatus",
    "PostVariant",
    "PubState",
    "Publication",
    "PublishAttempt",
    "Queue",
    "QueueItem",
    "QueueSlot",
    "QueueTarget",
    "QuotaBucket",
    "QuotaLedger",
    "Role",
    "SocialAccount",
    "TokenKind",
    "User",
    "UserSession",
    "WatchFolder",
    "WatchedFile",
    "Workspace",
]
