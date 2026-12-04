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
