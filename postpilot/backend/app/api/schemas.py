from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, EmailStr, Field


class ORM(BaseModel):
    model_config = ConfigDict(from_attributes=True)


# --- auth ---
class LoginIn(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=1024)


class LoginOut(BaseModel):
    two_factor_required: bool
    challenge_token: str | None = None
    csrf_token: str | None = None
    two_factor_setup_required: bool = False


class TwoFactorVerifyIn(BaseModel):
    challenge_token: str
    code: str = Field(min_length=6, max_length=32)


class CodeIn(BaseModel):
    code: str = Field(min_length=6, max_length=32)


class TwoFactorSetupOut(BaseModel):
    secret: str
    otpauth_uri: str


class RecoveryCodesOut(BaseModel):
    recovery_codes: list[str]


class ForgotIn(BaseModel):
    email: EmailStr


class ResetIn(BaseModel):
    token: str
    new_password: str = Field(min_length=1, max_length=1024)


class ChangePasswordIn(BaseModel):
    current_password: str
    new_password: str = Field(min_length=1, max_length=1024)


class MembershipOut(BaseModel):
    workspace_id: uuid.UUID
    workspace_name: str
    role: str


class MeOut(BaseModel):
    id: uuid.UUID
    email: str
    display_name: str | None
    totp_enabled: bool
    two_factor_setup_required: bool
    csrf_token: str | None
    memberships: list[MembershipOut]


class SessionOut(ORM):
    id: uuid.UUID
    ip: str | None
    user_agent: str | None
    created_at: datetime
    last_seen_at: datetime | None
    current: bool = False


# --- workspaces ---
class WorkspaceIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    timezone: str | None = None


class WorkspacePatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    timezone: str | None = None
    approval_required: bool | None = None
    guardrails: dict[str, Any] | None = None
    brand_voice: dict[str, Any] | None = None
    media_settings: dict[str, Any] | None = None


class WorkspaceOut(ORM):
    id: uuid.UUID
    name: str
    slug: str
    timezone: str
    approval_required: bool
    kill_switch: bool
    guardrails: dict[str, Any]
    brand_voice: dict[str, Any]
    media_settings: dict[str, Any] = {}
    role: str | None = None


class MemberIn(BaseModel):
    email: EmailStr
    role: str = Field(pattern="^(owner|editor|approver|viewer)$")


class MemberPatch(BaseModel):
    role: str = Field(pattern="^(owner|editor|approver|viewer)$")


class MemberOut(BaseModel):
    user_id: uuid.UUID
    email: str
    display_name: str | None
    role: str
    totp_enabled: bool


class KillSwitchIn(BaseModel):
    enabled: bool
    reason: str | None = Field(default=None, max_length=300)


# --- tokens ---
class TokenIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    kind: str = Field(default="personal", pattern="^(personal|agent)$")
    scopes: list[str] | None = None
    expires_at: datetime | None = None


class TokenOut(ORM):
    id: uuid.UUID
    name: str
    kind: str
    prefix: str
    scopes: list[str]
    created_at: datetime
    last_used_at: datetime | None
    expires_at: datetime | None
    revoked_at: datetime | None


class TokenCreatedOut(TokenOut):
    token: str


# --- audit ---
class AuditOut(ORM):
    id: uuid.UUID
    at: datetime
    actor_type: str
    actor_label: str | None
    action: str
    entity_type: str | None
    entity_id: str | None
    before: dict[str, Any] | None
    after: dict[str, Any] | None


class Page[T](BaseModel):
    items: list[T]
    next_cursor: str | None = None
