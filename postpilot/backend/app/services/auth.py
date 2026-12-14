"""Authentication: passwords, sessions, 2FA challenges, recovery codes, password reset."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core import security
from app.core.config import get_settings
from app.core.errors import Problem
from app.core.timeutil import utcnow
from app.db.models import OneTimePurpose, OneTimeToken, Role, User, UserSession
from app.db.models.workspace import Membership
from app.notify.email import send_email

CHALLENGE_TTL = timedelta(minutes=5)
CHALLENGE_MAX_ATTEMPTS = 5
RESET_TTL = timedelta(hours=1)


def normalize_email(email: str) -> str:
    return email.strip().lower()


def validate_password(password: str) -> None:
    n = get_settings().password_min_length
    if len(password) < n:
        raise Problem(422, "weak_password", f"password must be at least {n} characters")


def create_user(db: Session, email: str, password: str, display_name: str | None = None) -> User:
    email = normalize_email(email)
    validate_password(password)
    if db.scalar(select(User.id).where(User.email == email)):
        raise Problem(409, "email_taken", "a user with this email already exists")
    user = User(
        email=email, password_hash=security.hash_password(password), display_name=display_name
    )
    db.add(user)
    db.flush()
    return user


def authenticate(db: Session, email: str, password: str) -> User | None:
    user = db.scalar(select(User).where(User.email == normalize_email(email)))
    ok = security.verify_password(user.password_hash if user else None, password)
    if not ok or user is None or not user.is_active:
        return None
    if security.needs_rehash(user.password_hash):
        user.password_hash = security.hash_password(password)
    return user


# --- sessions ------------------------------------------------------------------------------
@dataclass
class NewSession:
    token: str
    session: UserSession


def create_session(
    db: Session, user: User, *, two_factor_passed: bool, ip: str | None, user_agent: str | None
) -> NewSession:
    raw = security.new_token()
    sess = UserSession(
        user_id=user.id,
        token_hash=security.sha256_hex(raw),
        csrf_token=security.new_token(24),
        two_factor_passed=two_factor_passed,
        ip=ip,
        user_agent=(user_agent or "")[:400] or None,
        expires_at=utcnow() + timedelta(hours=get_settings().session_ttl_hours),
        last_seen_at=utcnow(),
    )
    db.add(sess)
    user.last_login_at = utcnow()
    db.flush()
    return NewSession(raw, sess)


def session_from_token(db: Session, raw: str) -> UserSession | None:
    sess = db.scalar(select(UserSession).where(UserSession.token_hash == security.sha256_hex(raw)))
    now = utcnow()
    if sess is None or sess.revoked_at is not None or sess.expires_at <= now:
        return None
    if not sess.user.is_active:
        return None
    if sess.last_seen_at is None or now - sess.last_seen_at > timedelta(minutes=5):
        sess.last_seen_at = now
        db.commit()
    return sess


def revoke_session(db: Session, sess: UserSession) -> None:
    sess.revoked_at = utcnow()


def revoke_all_sessions(db: Session, user: User, except_id: object | None = None) -> None:
    stmt = (
        update(UserSession)
        .where(UserSession.user_id == user.id, UserSession.revoked_at.is_(None))
        .values(revoked_at=utcnow())
    )
    if except_id is not None:
        stmt = stmt.where(UserSession.id != except_id)
    db.execute(stmt)


# --- one-time tokens ---------------------------------------------------------------------------
def _issue(db: Session, user: User, purpose: OneTimePurpose, ttl: timedelta) -> str:
    raw = security.new_token()
    db.add(
        OneTimeToken(
            user_id=user.id,
            purpose=purpose.value,
            token_hash=security.sha256_hex(raw),
            expires_at=utcnow() + ttl,
        )
    )
    db.flush()
    return raw


def _lookup(db: Session, raw: str, purpose: OneTimePurpose) -> OneTimeToken | None:
    tok = db.scalar(
        select(OneTimeToken).where(
            OneTimeToken.token_hash == security.sha256_hex(raw),
            OneTimeToken.purpose == purpose.value,
        )
    )
    if tok is None or tok.used_at is not None or tok.expires_at <= utcnow():
        return None
    return tok


# --- 2FA ------------------------------------------------------------------------------------
def create_two_factor_challenge(db: Session, user: User) -> str:
    return _issue(db, user, OneTimePurpose.TWO_FACTOR_CHALLENGE, CHALLENGE_TTL)


def check_second_factor(user: User, code: str) -> bool:
    """TOTP code or an unused recovery code (which is then consumed)."""
    if not user.totp_enabled or not user.totp_secret:
        return False
    step = security.verify_totp(user.totp_secret, code, user.totp_last_step)
    if step is not None:
        user.totp_last_step = step
        return True
    hashed = security.sha256_hex(security.normalize_recovery_code(code))
    if hashed in (user.recovery_codes or []):
        user.recovery_codes = [h for h in user.recovery_codes if h != hashed]
        return True
    return False


def complete_two_factor_challenge(db: Session, raw: str, code: str) -> User:
    tok = _lookup(db, raw, OneTimePurpose.TWO_FACTOR_CHALLENGE)
    if tok is None:
        raise Problem(401, "challenge_expired", "login challenge expired; sign in again")
    tok.attempts += 1
    if tok.attempts > CHALLENGE_MAX_ATTEMPTS:
        tok.used_at = utcnow()
        db.commit()
        raise Problem(429, "too_many_attempts", "too many wrong codes; sign in again")
    user = db.get(User, tok.user_id)
    if user is None or not user.is_active or not check_second_factor(user, code):
        db.commit()
        raise Problem(
            401,
            "invalid_code",
            "that code is not valid",
            hint="use the current 6-digit code from your authenticator, or a recovery code",
        )
    tok.used_at = utcnow()
    return user


def start_totp_setup(user: User) -> tuple[str, str]:
    if user.totp_enabled:
        raise Problem(409, "two_factor_already_enabled", "2FA is already enabled")
    secret = security.new_totp_secret()
    user.totp_secret = secret
    user.totp_last_step = None
    return secret, security.totp_uri(secret, user.email)


def enable_totp(user: User, code: str) -> list[str]:
    if user.totp_enabled:
        raise Problem(409, "two_factor_already_enabled", "2FA is already enabled")
    if not user.totp_secret:
        raise Problem(409, "two_factor_not_started", "call /auth/2fa/setup first")
    step = security.verify_totp(user.totp_secret, code, None)
    if step is None:
        raise Problem(
            401,
            "invalid_code",
            "that code is not valid",
            hint="check your phone's clock and use the newest code",
        )
    user.totp_last_step = step
    user.totp_enabled = True
    codes = security.new_recovery_codes()
    user.recovery_codes = [security.sha256_hex(c) for c in codes]
    return codes


def regenerate_recovery_codes(user: User) -> list[str]:
    codes = security.new_recovery_codes()
    user.recovery_codes = [security.sha256_hex(c) for c in codes]
    return codes


def disable_totp(user: User) -> None:
    user.totp_enabled = False
    user.totp_secret = None
    user.totp_last_step = None
    user.recovery_codes = []


def is_owner_anywhere(db: Session, user: User) -> bool:
    return bool(
        db.scalar(
            select(Membership.id)
            .where(Membership.user_id == user.id, Membership.role == Role.OWNER.value)
            .limit(1)
        )
    )


def two_factor_setup_required(db: Session, user: User) -> bool:
    return (
        get_settings().require_2fa_for_owners
        and not user.totp_enabled
        and is_owner_anywhere(db, user)
    )


# --- password reset ------------------------------------------------------------------------
def request_password_reset(db: Session, email: str) -> None:
    user = db.scalar(select(User).where(User.email == normalize_email(email)))
    if user is None or not user.is_active:
        return  # same response either way: no account enumeration
    raw = _issue(db, user, OneTimePurpose.PASSWORD_RESET, RESET_TTL)
    link = f"{get_settings().web_base_url}/reset-password?token={raw}"
    db.commit()
    send_email(
        user.email,
        "Reset your PostPilot password",
        f"Use this link within 1 hour to set a new password:\n\n{link}\n\n"
        "If you didn't ask for this, ignore this email.",
    )


def reset_password(db: Session, raw: str, new_password: str) -> User:
    tok = _lookup(db, raw, OneTimePurpose.PASSWORD_RESET)
    if tok is None:
        raise Problem(400, "invalid_reset_token", "this reset link is invalid or expired")
    validate_password(new_password)
    user = db.get(User, tok.user_id)
    assert user is not None
    user.password_hash = security.hash_password(new_password)
    tok.used_at = utcnow()
    revoke_all_sessions(db, user)
    return user


def change_password(db: Session, user: User, current: str, new: str, keep_session: object) -> None:
    if not security.verify_password(user.password_hash, current):
        raise Problem(401, "invalid_password", "current password is wrong")
    validate_password(new)
    user.password_hash = security.hash_password(new)
    revoke_all_sessions(db, user, except_id=keep_session)
