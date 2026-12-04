from __future__ import annotations

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import AuditLog, User
from app.notify.email import OUTBOX
from tests.conftest import PASSWORD, Owner, enable_2fa, login


def test_login_wrong_password(client: TestClient, owner: Owner) -> None:
    r = client.post("/api/v1/auth/login", json={"email": owner.email, "password": "nope-nope"})
    assert r.status_code == 401
    assert r.headers["content-type"].startswith("application/problem+json")
    assert r.json()["code"] == "invalid_credentials"


def test_unknown_user_same_error(client: TestClient) -> None:
    r = client.post("/api/v1/auth/login", json={"email": "x@example.com", "password": "whatever1"})
    assert r.status_code == 401 and r.json()["code"] == "invalid_credentials"


def test_owner_must_set_up_2fa_before_using_api(client: TestClient, owner: Owner) -> None:
    headers = login(client, owner.email)
    me = client.get("/api/v1/auth/me").json()
    assert me["two_factor_setup_required"] is True
    r = client.get("/api/v1/workspaces/current")
    assert r.status_code == 403 and r.json()["code"] == "two_factor_setup_required"
    enable_2fa(client, headers, owner)
    assert client.get("/api/v1/workspaces/current").status_code == 200


def test_full_2fa_login_flow_and_recovery_code(client: TestClient, owner: Owner) -> None:
    headers = login(client, owner.email)
    codes = enable_2fa(client, headers, owner)
    client.post("/api/v1/auth/logout", headers=headers)
    assert client.get("/api/v1/auth/me").status_code == 401

    r = client.post("/api/v1/auth/login", json={"email": owner.email, "password": PASSWORD})
    body = r.json()
    assert body["two_factor_required"] and body["challenge_token"]
    assert client.get("/api/v1/auth/me").status_code == 401  # no session yet
    bad = client.post(
        "/api/v1/auth/2fa/verify",
        json={"challenge_token": body["challenge_token"], "code": "000000"},
    )
    assert bad.status_code == 401
    # TOTP replay of the code used during enable must fail; a recovery code works once
    ok = client.post(
        "/api/v1/auth/2fa/verify",
        json={"challenge_token": body["challenge_token"], "code": codes[0]},
    )
    assert ok.status_code == 200, ok.text
    assert client.get("/api/v1/workspaces/current").status_code == 200

    client.post("/api/v1/auth/logout", headers={"x-csrf-token": ok.json()["csrf_token"]})
    body = client.post(
        "/api/v1/auth/login", json={"email": owner.email, "password": PASSWORD}
    ).json()
    reuse = client.post(
        "/api/v1/auth/2fa/verify",
        json={"challenge_token": body["challenge_token"], "code": codes[0]},
    )
    assert reuse.status_code == 401  # recovery codes are single-use


def test_challenge_locks_after_too_many_attempts(client: TestClient, owner: Owner) -> None:
    headers = login(client, owner.email)
    enable_2fa(client, headers, owner)
    body = client.post(
        "/api/v1/auth/login", json={"email": owner.email, "password": PASSWORD}
    ).json()
    statuses = [
        client.post(
            "/api/v1/auth/2fa/verify",
            json={"challenge_token": body["challenge_token"], "code": "111111"},
        ).status_code
        for _ in range(6)
    ]
    assert statuses[-1] == 429


def test_csrf_required_for_cookie_writes(owner_client) -> None:  # type: ignore[no-untyped-def]
    client, headers, owner = owner_client
    r = client.post("/api/v1/workspaces", json={"name": "Brand B"})
    assert r.status_code == 403 and r.json()["code"] == "csrf_failed"
    r = client.post("/api/v1/workspaces", json={"name": "Brand B"}, headers=headers)
    assert r.status_code == 201


def test_login_rate_limited(client: TestClient, owner: Owner) -> None:
    codes = [
        client.post(
            "/api/v1/auth/login", json={"email": owner.email, "password": "bad-password"}
        ).status_code
        for _ in range(11)
    ]
    assert codes[-1] == 429


def test_password_reset_flow(client: TestClient, owner: Owner, db: Session) -> None:
    r = client.post("/api/v1/auth/password/forgot", json={"email": owner.email})
    assert r.status_code == 202
    client.post("/api/v1/auth/password/forgot", json={"email": "ghost@example.com"})
    assert len(OUTBOX) == 1
    token = OUTBOX[0].body.split("token=")[1].split()[0]
    assert (
        client.post(
            "/api/v1/auth/password/reset", json={"token": token, "new_password": "short"}
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/v1/auth/password/reset", json={"token": token, "new_password": "a-brand-new-pass"}
        ).status_code
        == 204
    )
    assert (
        client.post(
            "/api/v1/auth/password/reset", json={"token": token, "new_password": "another-new-pass"}
        ).status_code
        == 400
    )
    login(client, owner.email, "a-brand-new-pass")


def test_sessions_list_and_revoke(owner_client) -> None:  # type: ignore[no-untyped-def]
    client, headers, owner = owner_client
    sessions = client.get("/api/v1/auth/sessions").json()
    assert len(sessions) == 1 and sessions[0]["current"]
    r = client.delete(f"/api/v1/auth/sessions/{sessions[0]['id']}", headers=headers)
    assert r.status_code == 204
    assert client.get("/api/v1/auth/me").status_code == 401


def test_owner_cannot_disable_2fa_when_required(owner_client) -> None:  # type: ignore[no-untyped-def]
    client, headers, owner = owner_client
    r = client.post("/api/v1/auth/2fa/disable", json={"code": owner.code()}, headers=headers)
    assert r.status_code in (401, 409)  # 401 if the code was just used (replay), else 409


def test_secrets_are_encrypted_at_rest(owner_client, db: Session) -> None:  # type: ignore[no-untyped-def]
    client, headers, owner = owner_client
    from sqlalchemy import text

    raw = db.execute(text("SELECT totp_secret FROM users")).scalar_one()
    assert raw and owner.totp_secret not in raw
    user = db.scalar(select(User))
    assert user is not None and user.totp_secret == owner.totp_secret


def test_login_writes_audit(owner_client, db: Session) -> None:  # type: ignore[no-untyped-def]
    actions = set(db.scalars(select(AuditLog.action)))
    assert {"user.owner_created", "auth.login", "auth.2fa_enabled"} <= actions
