"""Single source of truth for what each role (and token scope) may do."""

from __future__ import annotations

from enum import StrEnum

from app.db.models.enums import Role


class Perm(StrEnum):
    WORKSPACE_READ = "workspace:read"
    WORKSPACE_MANAGE = "workspace:manage"
    MEMBERS_MANAGE = "members:manage"
    ACCOUNTS_READ = "accounts:read"
    ACCOUNTS_MANAGE = "accounts:manage"
    CONTENT_READ = "content:read"
    CONTENT_WRITE = "content:write"
    SCHEDULE_WRITE = "schedule:write"
    APPROVE = "approve"
    PUBLISH_NOW = "publish:now"
    ANALYTICS_READ = "analytics:read"
    SETTINGS_MANAGE = "settings:manage"
    KILL_SWITCH = "kill_switch"
    AUDIT_READ = "audit:read"
    TOKENS_MANAGE = "tokens:manage"


ALL = frozenset(Perm)
_READ = frozenset({Perm.WORKSPACE_READ, Perm.ACCOUNTS_READ, Perm.CONTENT_READ, Perm.ANALYTICS_READ})

ROLE_PERMS: dict[Role, frozenset[Perm]] = {
    Role.OWNER: ALL,
    Role.EDITOR: _READ
    | {Perm.CONTENT_WRITE, Perm.SCHEDULE_WRITE, Perm.PUBLISH_NOW, Perm.AUDIT_READ},
    Role.APPROVER: _READ | {Perm.APPROVE, Perm.AUDIT_READ},
    Role.VIEWER: _READ,
}

# The owner chose "allow everything" for the AI operator, so agent tokens default to all
# permissions of the user who created them (see DECISIONS.md). Narrower scopes can be set.
DEFAULT_AGENT_SCOPES = ["*"]


def perms_for(role: str, scopes: list[str] | None = None) -> frozenset[Perm]:
    base = ROLE_PERMS[Role(role)]
    if scopes is None or "*" in scopes:
        return base
    return base & frozenset(Perm(s) for s in scopes if s in Perm._value2member_map_)
