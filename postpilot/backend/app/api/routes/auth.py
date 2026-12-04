from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import (
    CSRF_COOKIE,
    SESSION_COOKIE,
    AuthContext,
    client_ip,
    get_auth,
    get_full_auth,
    get_limiter,
)
from app.api.schemas import (
    ChangePasswordIn,
    CodeIn,
    ForgotIn,
    LoginIn,
    LoginOut,
    MembershipOut,
    MeOut,
    RecoveryCodesOut,
    ResetIn,
    SessionOut,
    TwoFactorSetupOut,
    TwoFactorVerifyIn,
)
from app.core.config import get_settings
from app.core.errors import Problem, not_found
from app.core.ratelimit import RateLimiter
from app.db.models import ActorType, User, UserSession
from app.db.session import get_db
from app.services import audit
from app.services import auth as svc

router = APIRouter(prefix="/auth", tags=["auth"])


def _set_session_cookies(response: Response, token: str, csrf: str) -> None:
    s = get_settings()
    max_age = s.session_ttl_hours * 3600
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=max_age,
        httponly=True,
        secure=s.cookie_secure,
        samesite="lax",
        path="/",
    )
    response.set_cookie(
        CSRF_COOKIE,
        csrf,
        max_age=max_age,
        httponly=False,
        secure=s.cookie_secure,
        samesite="lax",
        path="/",
    )


def _clear_cookies(response: Response) -> None:
    response.delete_cookie(SESSION_COOKIE, path="/")
    response.delete_cookie(CSRF_COOKIE, path="/")


def _actor(request: Request, user: User) -> audit.Actor:
    return audit.Actor(
        type=ActorType.USER,
        id=str(user.id),
        label=user.email,
        ip=client_ip(request),
        user_agent=request.headers.get("user-agent"),
        request_id=getattr(request.state, "request_id", None),
    )


def _rate_limit(limiter: RateLimiter, request: Request, key: str) -> None:
    s = get_settings()
    ip = client_ip(request) or "unknown"
    for k, limit in ((f"{key}:{ip}", s.login_rate_limit * 5), (key, s.login_rate_limit)):
        res = limiter.hit(k, limit, s.login_rate_window_s)
        if not res.allowed:
            raise Problem(
                429,
                "rate_limited",
                "too many attempts; wait and try again",
                headers={"Retry-After": str(res.retry_after_s)},
                retry_after_s=res.retry_after_s,
            )


@router.post("/login", response_model=LoginOut)
def login(
    body: LoginIn,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
    limiter: RateLimiter = Depends(get_limiter),
) -> LoginOut:
    _rate_limit(limiter, request, f"login:{body.email.lower()}")
    user = svc.authenticate(db, body.email, body.password)
    if user is None:
        audit.record(
            db,
            audit.Actor(type=ActorType.USER, label=body.email.lower(), ip=client_ip(request)),
            "auth.login_failed",
        )
        db.commit()
        raise Problem(401, "invalid_credentials", "email or password is wrong")
    if user.totp_enabled:
        challenge = svc.create_two_factor_challenge(db, user)
        db.commit()
        return LoginOut(two_factor_required=True, challenge_token=challenge)
    new = svc.create_session(
        db,
        user,
        two_factor_passed=False,
        ip=client_ip(request),
        user_agent=request.headers.get("user-agent"),
    )
    audit.record(db, _actor(request, user), "auth.login", entity_type="user", entity_id=user.id)
    db.commit()
    _set_session_cookies(response, new.token, new.session.csrf_token)
    return LoginOut(
        two_factor_required=False,
        csrf_token=new.session.csrf_token,
        two_factor_setup_required=svc.two_factor_setup_required(db, user),
    )


@router.post("/2fa/verify", response_model=LoginOut)
def verify_two_factor(
    body: TwoFactorVerifyIn,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
    limiter: RateLimiter = Depends(get_limiter),
) -> LoginOut:
    _rate_limit(limiter, request, f"2fa:{body.challenge_token[:16]}")
    user = svc.complete_two_factor_challenge(db, body.challenge_token, body.code)
    new = svc.create_session(
        db,
        user,
        two_factor_passed=True,
        ip=client_ip(request),
        user_agent=request.headers.get("user-agent"),
    )
    audit.record(
        db,
        _actor(request, user),
        "auth.login",
        entity_type="user",
        entity_id=user.id,
        after={"two_factor": True},
    )
    db.commit()
    _set_session_cookies(response, new.token, new.session.csrf_token)
    return LoginOut(two_factor_required=False, csrf_token=new.session.csrf_token)


@router.post("/logout", status_code=204)
def logout(
    request: Request,
    response: Response,
    auth: AuthContext = Depends(get_auth),
    db: Session = Depends(get_db),
) -> Response:
    if auth.session is not None:
        svc.revoke_session(db, auth.session)
        audit.record(
            db, auth.actor(request), "auth.logout", entity_type="user", entity_id=auth.user.id
        )
        db.commit()
    response.status_code = 204
    _clear_cookies(response)
    return response


@router.get("/me", response_model=MeOut)
def me(auth: AuthContext = Depends(get_auth), db: Session = Depends(get_db)) -> MeOut:
    u = auth.user
    return MeOut(
        id=u.id,
        email=u.email,
        display_name=u.display_name,
        totp_enabled=u.totp_enabled,
        two_factor_setup_required=auth.session is not None and svc.two_factor_setup_required(db, u),
        csrf_token=auth.session.csrf_token if auth.session else None,
        memberships=[
            MembershipOut(workspace_id=m.workspace_id, workspace_name=m.workspace.name, role=m.role)
            for m in sorted(u.memberships, key=lambda m: m.created_at)
        ],
    )


@router.post("/2fa/setup", response_model=TwoFactorSetupOut)
def two_factor_setup(
    auth: AuthContext = Depends(get_auth), db: Session = Depends(get_db)
) -> TwoFactorSetupOut:
    secret, uri = svc.start_totp_setup(auth.user)
    db.commit()
    return TwoFactorSetupOut(secret=secret, otpauth_uri=uri)


@router.post("/2fa/enable", response_model=RecoveryCodesOut)
def two_factor_enable(
    body: CodeIn,
    request: Request,
    auth: AuthContext = Depends(get_auth),
    db: Session = Depends(get_db),
) -> RecoveryCodesOut:
    codes = svc.enable_totp(auth.user, body.code)
    if auth.session is not None:
        auth.session.two_factor_passed = True
        svc.revoke_all_sessions(db, auth.user, except_id=auth.session.id)
    audit.record(
        db, auth.actor(request), "auth.2fa_enabled", entity_type="user", entity_id=auth.user.id
    )
    db.commit()
    return RecoveryCodesOut(recovery_codes=codes)


@router.post("/2fa/disable", status_code=204)
def two_factor_disable(
    body: CodeIn,
    request: Request,
    auth: AuthContext = Depends(get_full_auth),
    db: Session = Depends(get_db),
) -> Response:
    if not svc.check_second_factor(auth.user, body.code):
        raise Problem(401, "invalid_code", "that code is not valid")
    if get_settings().require_2fa_for_owners and svc.is_owner_anywhere(db, auth.user):
        raise Problem(
            409,
            "two_factor_required_for_owners",
            "owners can't turn off 2FA while REQUIRE_2FA_FOR_OWNERS is on",
        )
    svc.disable_totp(auth.user)
    audit.record(
        db, auth.actor(request), "auth.2fa_disabled", entity_type="user", entity_id=auth.user.id
    )
    db.commit()
    return Response(status_code=204)


@router.post("/2fa/recovery-codes", response_model=RecoveryCodesOut)
def regenerate_codes(
    body: CodeIn,
    request: Request,
    auth: AuthContext = Depends(get_full_auth),
    db: Session = Depends(get_db),
) -> RecoveryCodesOut:
    if not svc.check_second_factor(auth.user, body.code):
        raise Problem(401, "invalid_code", "that code is not valid")
    codes = svc.regenerate_recovery_codes(auth.user)
    audit.record(
        db,
        auth.actor(request),
        "auth.recovery_codes_regenerated",
        entity_type="user",
        entity_id=auth.user.id,
    )
    db.commit()
    return RecoveryCodesOut(recovery_codes=codes)


@router.post("/password/forgot", status_code=202)
def forgot_password(
    body: ForgotIn,
    request: Request,
    db: Session = Depends(get_db),
    limiter: RateLimiter = Depends(get_limiter),
) -> dict[str, str]:
    _rate_limit(limiter, request, f"forgot:{body.email.lower()}")
    svc.request_password_reset(db, body.email)
    return {"status": "if that account exists, a reset email is on its way"}


@router.post("/password/reset", status_code=204)
def reset_password(body: ResetIn, request: Request, db: Session = Depends(get_db)) -> Response:
    user = svc.reset_password(db, body.token, body.new_password)
    audit.record(
        db, _actor(request, user), "auth.password_reset", entity_type="user", entity_id=user.id
    )
    db.commit()
    return Response(status_code=204)


@router.post("/password/change", status_code=204)
def change_password(
    body: ChangePasswordIn,
    request: Request,
    auth: AuthContext = Depends(get_full_auth),
    db: Session = Depends(get_db),
) -> Response:
    if auth.session is None:
        raise Problem(403, "session_required", "change your password from a signed-in session")
    svc.change_password(db, auth.user, body.current_password, body.new_password, auth.session.id)
    audit.record(
        db, auth.actor(request), "auth.password_changed", entity_type="user", entity_id=auth.user.id
    )
    db.commit()
    return Response(status_code=204)


@router.get("/sessions", response_model=list[SessionOut])
def list_sessions(
    auth: AuthContext = Depends(get_full_auth), db: Session = Depends(get_db)
) -> list[SessionOut]:
    rows = db.scalars(
        select(UserSession)
        .where(UserSession.user_id == auth.user.id, UserSession.revoked_at.is_(None))
        .order_by(UserSession.created_at.desc())
    ).all()
    out = []
    for r in rows:
        item = SessionOut.model_validate(r)
        item.current = auth.session is not None and r.id == auth.session.id
        out.append(item)
    return out


@router.delete("/sessions/{session_id}", status_code=204)
def revoke_session(
    session_id: uuid.UUID,
    request: Request,
    auth: AuthContext = Depends(get_full_auth),
    db: Session = Depends(get_db),
) -> Response:
    sess = db.get(UserSession, session_id)
    if sess is None or sess.user_id != auth.user.id:
        raise not_found("session")
    svc.revoke_session(db, sess)
    audit.record(
        db, auth.actor(request), "auth.session_revoked", entity_type="session", entity_id=sess.id
    )
    db.commit()
    return Response(status_code=204)
