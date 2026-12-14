"""REST flows for stage 2: accounts (demo + OAuth), media upload, posts, publish now."""

from __future__ import annotations

from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest
import respx
from fastapi.testclient import TestClient

from app.core.config import get_settings
from app.platforms.youtube import API, TOKEN_URL
from tests.conftest import Owner, login

V1 = "/api/v1"


def upload(client: TestClient, h: dict[str, str], video: Path) -> dict:
    with video.open("rb") as f:
        r = client.post(f"{V1}/media", files={"file": ("short.mp4", f, "video/mp4")}, headers=h)
    assert r.status_code == 201, r.text
    return r.json()


def demo_youtube(client: TestClient, h: dict[str, str]) -> dict:
    r = client.post(f"{V1}/accounts/connect/youtube", json={}, headers=h)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["authorization_url"] is None and body["account"]["is_demo"] is True
    return body["account"]


def test_upload_probe_and_signed_file(owner_client, sample_video: Path) -> None:
    client, h, _ = owner_client
    m = upload(client, h, sample_video)
    assert m["kind"] == "video" and m["status"] == "ready"
    assert (m["width"], m["height"]) == (360, 640)
    assert 3900 <= m["duration_ms"] <= 4100
    r = client.get(m["url"])
    assert r.status_code == 200 and r.content == sample_video.read_bytes()
    assert client.get(m["url"].replace("sig=", "sig=0")).status_code == 404
    # The same file again is flagged as a duplicate.
    assert upload(client, h, sample_video)["duplicate_of"] == m["id"]


def test_rejects_unsupported_file(owner_client, tmp_path: Path) -> None:
    client, h, _ = owner_client
    r = client.post(f"{V1}/media", files={"file": ("x.txt", b"hello", "text/plain")}, headers=h)
    assert r.status_code == 415 and r.json()["code"] == "unsupported_media_type"


def test_path_import_needs_allowed_roots(
    owner_client, sample_video: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, h, _ = owner_client
    r = client.post(f"{V1}/media/import-path", json={"path": str(sample_video)}, headers=h)
    assert r.status_code == 403 and r.json()["code"] == "path_import_disabled"
    monkeypatch.setenv("IMPORT_ROOTS", str(sample_video.parent))
    get_settings.cache_clear()
    r = client.post(f"{V1}/media/import-path", json={"path": str(sample_video)}, headers=h)
    assert r.status_code == 201, r.text
    r = client.post(f"{V1}/media/import-path", json={"path": "/etc/passwd"}, headers=h)
    assert r.status_code == 403 and r.json()["code"] == "path_not_allowed"


def test_post_now_dry_run_flow(owner_client, sample_video: Path) -> None:
    client, h, _ = owner_client
    acct = demo_youtube(client, h)
    m = upload(client, h, sample_video)
    r = client.post(
        f"{V1}/posts",
        json={
            "media_ids": [m["id"]],
            "variants": {
                "youtube": {
                    "title": "Day 1",
                    "caption": "Money tip",
                    "hashtags": ["#shorts", "money"],
                }
            },
        },
        headers=h,
    )
    assert r.status_code == 201, r.text
    post = r.json()
    assert post["status"] == "approved"  # auto-approve is the default
    r = client.post(
        f"{V1}/posts/{post['id']}/publish-now", json={"account_ids": [acct["id"]]}, headers=h
    )
    assert r.status_code == 200, r.text
    post = r.json()
    assert post["status"] == "published"
    (pub,) = post["publications"]
    assert pub["state"] == "published" and pub["remote_url"].startswith("dryrun://youtube/")
    assert pub["dry_run"] is True
    # Repeating is safe: no duplicate publish.
    r = client.post(
        f"{V1}/posts/{post['id']}/publish-now", json={"account_ids": [acct["id"]]}, headers=h
    )
    assert r.status_code == 409 and r.json()["code"] == "already_published"
    r = client.get(f"{V1}/publications/{pub['id']}/attempts", headers=h)
    assert [a["outcome"] for a in r.json()] == ["published"]
    audit = client.get(f"{V1}/audit-log?action=publication.", headers=h).json()["items"]
    assert audit[0]["action"] == "publication.published"


def test_variant_limits(owner_client, sample_video: Path) -> None:
    client, h, _ = owner_client
    m = upload(client, h, sample_video)
    r = client.post(
        f"{V1}/posts",
        json={"media_ids": [m["id"]], "variants": {"youtube": {"title": "x" * 101}}},
        headers=h,
    )
    assert r.status_code == 422 and r.json()["code"] == "variant_invalid"
    tags = [f"t{i}" for i in range(16)]
    r = client.post(
        f"{V1}/posts",
        json={"media_ids": [m["id"]], "variants": {"youtube": {"title": "ok", "hashtags": tags}}},
        headers=h,
    )
    assert r.status_code == 201 and "ignores all hashtags" in r.json()["warnings"][0]


def test_approval_required_blocks_publish(owner_client, sample_video: Path) -> None:
    client, h, o = owner_client
    client.patch(f"{V1}/workspaces/{o.workspace_id}", json={"approval_required": True}, headers=h)
    acct = demo_youtube(client, h)
    m = upload(client, h, sample_video)
    post = client.post(f"{V1}/posts", json={"media_ids": [m["id"]]}, headers=h).json()
    assert post["status"] == "draft"
    r = client.post(
        f"{V1}/posts/{post['id']}/publish-now", json={"account_ids": [acct["id"]]}, headers=h
    )
    assert r.status_code == 409 and r.json()["code"] == "post_not_approved"
    assert client.post(f"{V1}/posts/{post['id']}/approve", headers=h).json()["status"] == "approved"
    r = client.post(
        f"{V1}/posts/{post['id']}/publish-now", json={"account_ids": [acct["id"]]}, headers=h
    )
    assert r.json()["status"] == "published"


def test_kill_switch_blocks_publish_now(owner_client, sample_video: Path) -> None:
    client, h, o = owner_client
    acct = demo_youtube(client, h)
    m = upload(client, h, sample_video)
    post = client.post(f"{V1}/posts", json={"media_ids": [m["id"]]}, headers=h).json()
    client.post(f"{V1}/workspaces/{o.workspace_id}/kill-switch", json={"enabled": True}, headers=h)
    r = client.post(
        f"{V1}/posts/{post['id']}/publish-now", json={"account_ids": [acct["id"]]}, headers=h
    )
    assert r.status_code == 409 and r.json()["code"] == "kill_switch_on"


def test_viewer_cannot_publish_or_connect(owner_client, sample_video: Path, db) -> None:
    import uuid

    from app.db.models import Membership
    from app.services.auth import create_user

    client, h, o = owner_client
    acct = demo_youtube(client, h)
    m = upload(client, h, sample_video)
    post = client.post(f"{V1}/posts", json={"media_ids": [m["id"]]}, headers=h).json()
    v = create_user(db, "viewer@example.com", "viewer-password-1")
    db.add(Membership(user_id=v.id, workspace_id=uuid.UUID(o.workspace_id), role="viewer"))
    db.commit()
    client.cookies.clear()
    vh = login(client, "viewer@example.com", "viewer-password-1")
    r = client.post(
        f"{V1}/posts/{post['id']}/publish-now", json={"account_ids": [acct["id"]]}, headers=vh
    )
    assert r.status_code == 403
    assert client.post(f"{V1}/accounts/connect/youtube", json={}, headers=vh).status_code == 403
    assert client.get(f"{V1}/accounts", headers=vh).status_code == 200


def test_account_mode_rules(owner_client) -> None:
    client, h, _ = owner_client
    acct = demo_youtube(client, h)
    r = client.patch(f"{V1}/accounts/{acct['id']}", json={"mode": "live"}, headers=h)
    assert r.status_code == 400 and r.json()["code"] == "demo_account_cannot_go_live"
    r = client.patch(
        f"{V1}/accounts/{acct['id']}", json={"paused": True, "daily_minimum": 4}, headers=h
    )
    assert r.json()["status"] == "paused" and r.json()["daily_minimum"] == 4
    assert client.delete(f"{V1}/accounts/{acct['id']}", headers=h).status_code == 204
    assert client.get(f"{V1}/accounts", headers=h).json() == []


def test_youtube_oauth_round_trip(owner_client, monkeypatch: pytest.MonkeyPatch) -> None:
    client, h, _ = owner_client
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "123-abc.apps.googleusercontent.com")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "s3cret")
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://pp.example")
    monkeypatch.setenv("WEB_BASE_URL", "https://app.pp.example")
    get_settings.cache_clear()
    r = client.post(
        f"{V1}/accounts/connect/youtube", json={"features": ["first_comment"]}, headers=h
    )
    assert r.status_code == 200, r.text
    url = r.json()["authorization_url"]
    q = parse_qs(urlparse(url).query)
    assert q["redirect_uri"] == ["https://pp.example/api/v1/oauth/youtube/callback"]
    assert "youtube.force-ssl" in q["scope"][0]
    state = q["state"][0]
    with respx.mock(assert_all_called=False) as m:
        m.post(TOKEN_URL).respond(
            200,
            json={
                "access_token": "at",
                "refresh_token": "rt",
                "expires_in": 3600,
                "scope": q["scope"][0],
            },
        )
        m.get(f"{API}/channels").respond(
            200,
            json={
                "items": [
                    {
                        "id": "UCx",
                        "snippet": {"title": "Chan", "customUrl": "@chan"},
                        "contentDetails": {},
                    }
                ]
            },
        )
        r = client.get(
            f"{V1}/oauth/youtube/callback",
            params={"code": "c", "state": state},
            follow_redirects=False,
        )
        assert r.status_code == 307
        assert r.headers["location"].startswith("https://app.pp.example/accounts?connected=")
        # The state is single-use.
        r2 = client.get(
            f"{V1}/oauth/youtube/callback",
            params={"code": "c", "state": state},
            follow_redirects=False,
        )
        assert "error=oauth_state_expired" in r2.headers["location"]
    accts = client.get(f"{V1}/accounts", headers=h).json()
    assert accts[0]["handle"] == "@chan" and accts[0]["is_demo"] is False
    assert accts[0]["mode"] == "dry_run"  # going live is always a deliberate step
    assert "access_token" not in accts[0]  # tokens never leave the server


def test_oauth_callback_rejects_unknown_state(client: TestClient) -> None:
    r = client.get(
        f"{V1}/oauth/youtube/callback",
        params={"code": "c", "state": "nope"},
        follow_redirects=False,
    )
    assert "error=oauth_state_invalid" in r.headers["location"]


def test_publication_actions(owner_client, sample_video: Path) -> None:
    client, h, _ = owner_client
    acct = demo_youtube(client, h)
    m = upload(client, h, sample_video)
    post = client.post(
        f"{V1}/posts",
        json={
            "media_ids": [m["id"]],
            "variants": {"youtube": {"options": {"mock": {"fail": "permanent"}}}},
        },
        headers=h,
    ).json()
    post = client.post(
        f"{V1}/posts/{post['id']}/publish-now", json={"account_ids": [acct["id"]]}, headers=h
    ).json()
    assert post["status"] == "failed"
    pub = post["publications"][0]
    r = client.post(f"{V1}/publications/{pub['id']}/action", json={"action": "cancel"}, headers=h)
    assert r.status_code == 409
    client.patch(
        f"{V1}/posts/{post['id']}", json={"variants": {"youtube": {"title": "fixed"}}}, headers=h
    )
    r = client.post(f"{V1}/publications/{pub['id']}/action", json={"action": "retry"}, headers=h)
    assert r.status_code == 200 and r.json()["state"] == "published"


def test_owner_type_hint(owner: Owner) -> None:  # keeps the fixture import used for type hints
    assert owner.email
