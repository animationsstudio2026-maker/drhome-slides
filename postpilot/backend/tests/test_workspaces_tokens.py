from __future__ import annotations

import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.db.models import AuditLog
from app.services.audit import AuditImmutableError
from tests.conftest import login


def test_current_workspace_defaults(owner_client) -> None:  # type: ignore[no-untyped-def]
    client, headers, owner = owner_client
    ws = client.get("/api/v1/workspaces/current").json()
    assert ws["timezone"] == "America/Los_Angeles"
    assert ws["guardrails"]["daily_minimum"] == {"youtube": 3, "instagram": 3, "tiktok": 3}
    assert ws["role"] == "owner"


def test_update_workspace_validates_timezone(owner_client) -> None:  # type: ignore[no-untyped-def]
    client, headers, owner = owner_client
    wid = owner.workspace_id
    r = client.patch(f"/api/v1/workspaces/{wid}", json={"timezone": "Mars/Base"}, headers=headers)
    assert r.status_code == 422 and r.json()["code"] == "invalid_timezone"
    r = client.patch(
        f"/api/v1/workspaces/{wid}", json={"timezone": "Europe/London"}, headers=headers
    )
    assert r.status_code == 200 and r.json()["timezone"] == "Europe/London"
    log = client.get("/api/v1/audit-log", params={"action": "workspace.updated"}).json()
    assert log["items"][0]["after"] == {"timezone": "Europe/London"}


def test_members_roles_and_last_owner(owner_client) -> None:  # type: ignore[no-untyped-def]
    client, headers, owner = owner_client
    wid = owner.workspace_id
    r = client.post(
        f"/api/v1/workspaces/{wid}/members",
        json={"email": "ed@example.com", "role": "editor"},
        headers=headers,
    )
    assert r.status_code == 201
    members = client.get(f"/api/v1/workspaces/{wid}/members").json()
    assert {m["role"] for m in members} == {"owner", "editor"}
    r = client.patch(
        f"/api/v1/workspaces/{wid}/members/{owner.user_id}",
        json={"role": "viewer"},
        headers=headers,
    )
    assert r.status_code == 409 and r.json()["code"] == "last_owner"


def test_viewer_cannot_write(client: TestClient, owner_client, db: Session) -> None:  # type: ignore[no-untyped-def]
    _, headers, owner = owner_client
    from app.db.models import Membership
    from app.services.auth import create_user

    v = create_user(db, "viewer@example.com", "viewer-password-1")
    db.add(Membership(user_id=v.id, workspace_id=uuid.UUID(owner.workspace_id), role="viewer"))
    db.commit()
    client.cookies.clear()
    vh = login(client, "viewer@example.com", "viewer-password-1")
    assert client.get("/api/v1/workspaces/current").status_code == 200  # viewers need no 2FA
    r = client.patch(f"/api/v1/workspaces/{owner.workspace_id}", json={"name": "x"}, headers=vh)
    assert r.status_code == 403 and "workspace:manage" in r.json()["detail"]
    r = client.post(
        f"/api/v1/workspaces/{owner.workspace_id}/kill-switch", json={"enabled": True}, headers=vh
    )
    assert r.status_code == 403


def test_agent_token_full_access_by_default(owner_client) -> None:  # type: ignore[no-untyped-def]
    client, headers, owner = owner_client
    r = client.post("/api/v1/api-tokens", json={"name": "claude", "kind": "agent"}, headers=headers)
    assert r.status_code == 201
    raw = r.json()["token"]
    assert raw.startswith("pp_") and r.json()["scopes"] == ["*"]
    client.cookies.clear()
    bearer = {"authorization": f"Bearer {raw}"}
    # no CSRF needed for bearer auth; agent can use the kill switch (owner allowed everything)
    r = client.post(
        f"/api/v1/workspaces/{owner.workspace_id}/kill-switch",
        json={"enabled": True, "reason": "test"},
        headers=bearer,
    )
    assert r.status_code == 200 and r.json()["kill_switch"] is True
    log = client.get(
        "/api/v1/audit-log", params={"action": "workspace.kill_switch"}, headers=bearer
    ).json()
    assert log["items"][0]["actor_type"] == "agent"
    assert log["items"][0]["actor_label"] == "agent:claude"


def test_scoped_token_and_revocation(owner_client) -> None:  # type: ignore[no-untyped-def]
    client, headers, owner = owner_client
    r = client.post(
        "/api/v1/api-tokens", json={"name": "ro", "scopes": ["workspace:read"]}, headers=headers
    )
    tok = r.json()
    bearer = {"authorization": f"Bearer {tok['token']}"}
    assert client.get("/api/v1/workspaces/current", headers=bearer).status_code == 200
    assert (
        client.post(
            f"/api/v1/workspaces/{owner.workspace_id}/kill-switch",
            json={"enabled": True},
            headers=bearer,
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/api/v1/api-tokens", json={"name": "x", "scopes": ["nope"]}, headers=headers
        ).status_code
        == 422
    )
    assert client.delete(f"/api/v1/api-tokens/{tok['id']}", headers=headers).status_code == 204
    assert client.get("/api/v1/workspaces/current", headers=bearer).status_code == 401


def test_global_kill_switch(owner_client) -> None:  # type: ignore[no-untyped-def]
    client, headers, owner = owner_client
    r = client.post(
        "/api/v1/system/kill-switch", json={"enabled": True, "reason": "storm"}, headers=headers
    )
    assert r.status_code == 200 and r.json()["enabled"] is True
    st = client.get("/api/v1/system/status").json()
    assert st["kill_switch"]["global"]["enabled"] is True and st["mode"] == "dry_run"


def test_audit_pagination(owner_client) -> None:  # type: ignore[no-untyped-def]
    client, headers, owner = owner_client
    for i in range(5):
        client.patch(
            f"/api/v1/workspaces/{owner.workspace_id}", json={"name": f"N{i}"}, headers=headers
        )
    p1 = client.get("/api/v1/audit-log", params={"limit": 3}).json()
    assert len(p1["items"]) == 3 and p1["next_cursor"]
    p2 = client.get("/api/v1/audit-log", params={"limit": 3, "cursor": p1["next_cursor"]}).json()
    ids1 = {i["id"] for i in p1["items"]}
    assert ids1.isdisjoint({i["id"] for i in p2["items"]})


def test_audit_is_append_only_in_orm(owner_client, db: Session) -> None:  # type: ignore[no-untyped-def]
    from sqlalchemy import select

    entry = db.scalars(select(AuditLog)).first()
    assert entry is not None
    entry.action = "tampered"
    with pytest.raises(AuditImmutableError):
        db.commit()
    db.rollback()
    db.delete(db.scalars(select(AuditLog)).first())
    with pytest.raises(AuditImmutableError):
        db.commit()


def test_health(client: TestClient) -> None:
    assert client.get("/health").json()["status"] == "ok"
    r = client.get("/health/ready")
    assert r.status_code == 503  # redis is intentionally unreachable in tests
    body = r.json()
    assert body["checks"]["database"]["ok"] is True and body["checks"]["redis"]["ok"] is False
    assert r.headers["x-request-id"]
