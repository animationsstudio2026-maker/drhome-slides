"""Stage 8: AI captions (mocked SDK), notifications, OAuth 2.1 for MCP, approvals, library."""

from __future__ import annotations

import base64
import hashlib
import json
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
import respx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.errors import Problem
from app.db.models import Post, Publication, PubState, Workspace
from app.services import ai, alerts, media, notify, posts
from app.services.audit import Actor
from app.services.bootstrap import create_owner
from tests.test_mcp import ACCEPT, Mcp

ACTOR = Actor.system("test")
PUBLIC_IP = "93.184.216.34"


@pytest.fixture
def ws(db: Session) -> Workspace:
    _, w = create_owner(db, "s8@example.com", "correct-horse-battery")
    return w


def new_post(db: Session, ws: Workspace, video: Path, **kw: Any) -> Post:
    with video.open("rb") as f:
        asset = media.ingest_stream(db, ws.id, f, "talk.mp4", "video/mp4", ACTOR)
    post, _ = posts.create_post(db, ws, ACTOR, media_ids=[asset.id], **kw)
    return post


# --- AI ------------------------------------------------------------------------------------------
class FakeMessages:
    def __init__(self, result: ai.CaptionSet | Exception) -> None:
        self.result = result
        self.calls: list[dict[str, Any]] = []

    def parse(self, **kw: Any) -> Any:
        self.calls.append(kw)
        if isinstance(self.result, Exception):
            raise self.result
        return SimpleNamespace(
            parsed_output=self.result,
            stop_reason="end_turn",
            usage=SimpleNamespace(cache_read_input_tokens=0),
        )


@pytest.fixture
def fake_ai(monkeypatch: pytest.MonkeyPatch) -> FakeMessages:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    get_settings.cache_clear()
    fm = FakeMessages(
        ai.CaptionSet(
            youtube=ai.PlatformCaption(
                title="T" * 150,
                caption="Saving tips that work",
                hashtags=["#shorts", "money", "money"],
            ),
            instagram=ai.PlatformCaption(
                caption="Hook line\nValue\nSave this",
                hashtags=[f"tag{i}" for i in range(40)],
                first_comment="Link in bio",
            ),
            tiktok=ai.PlatformCaption(
                caption="x" * 3000,
                hashtags=["fyp", "#money tips"],
                first_comment="ignored on tiktok",
            ),
        )
    )
    monkeypatch.setattr(ai, "_client", lambda: SimpleNamespace(messages=fm))
    return fm


def test_ai_captions_enforce_limits_and_save(
    db: Session, ws: Workspace, sample_video: Path, fake_ai: FakeMessages
) -> None:
    ws.brand_voice = {"tone": "friendly, no hype", "hashtags": ["mybrand"]}
    db.commit()
    post = new_post(db, ws, sample_video, title_internal="How I save $500")
    out = ai.generate(db, ws, post)
    assert len(out["youtube"]["title"]) <= 100 and out["youtube"]["title"].endswith("…")
    assert out["youtube"]["hashtags"] == ["shorts", "money"]
    assert len(out["instagram"]["hashtags"]) == 15
    assert out["instagram"]["first_comment"] == "Link in bio"
    assert (
        out["tiktok"]["hashtags"] == ["fyp", "moneytips"] and "first_comment" not in out["tiktok"]
    )
    assert len(posts.render_caption(out["tiktok"]["caption"], out["tiktok"]["hashtags"])) <= 2200
    db.refresh(post)
    assert post.ai_generated and post.ai_status == "done"
    assert {v.platform for v in post.variants} == {"youtube", "instagram", "tiktok"}

    call = fake_ai.calls[0]
    assert (
        call["model"] == get_settings().anthropic_model and call["output_format"] is ai.CaptionSet
    )
    assert call["system"][1]["cache_control"] == {"type": "ephemeral"}
    assert "friendly, no hype" in call["system"][1]["text"]
    content = call["messages"][0]["content"]
    images = [c for c in content if c["type"] == "image"]
    assert len(images) == 3 and images[0]["source"]["media_type"] == "image/jpeg"
    assert "How I save $500" in content[-1]["text"]


def test_ai_not_configured_and_api_errors(
    db: Session, ws: Workspace, sample_video: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import anthropic

    post = new_post(db, ws, sample_video)
    with pytest.raises(Problem) as ei:
        ai.generate(db, ws, post)
    assert ei.value.code == "ai_not_configured"
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    get_settings.cache_clear()
    err = anthropic.APIConnectionError(request=httpx.Request("POST", "https://api.anthropic.com"))
    fm = FakeMessages(err)
    monkeypatch.setattr(ai, "_client", lambda: SimpleNamespace(messages=fm))
    with pytest.raises(Problem) as ei:
        ai.generate(db, ws, post)
    assert ei.value.code == "ai_failed"


def test_autocaption_only_fills_posts_without_text(
    db: Session, ws: Workspace, sample_video: Path, fake_ai: FakeMessages
) -> None:
    bare = new_post(db, ws, sample_video)
    written = new_post(
        db, ws, sample_video, variants={"youtube": {"title": "Mine", "caption": "x"}}
    )
    assert ai.autocaption_pending(db) == {"done": 1, "failed": 0}
    db.refresh(bare)
    db.refresh(written)
    assert bare.ai_status == "done" and written.ai_status == "skipped"
    assert next(v for v in written.variants if v.platform == "youtube").title == "Mine"
    assert ai.autocaption_pending(db) == {"done": 0, "failed": 0}  # once only
    ws.brand_voice = {"auto_captions": False}
    db.commit()
    new_post(db, ws, sample_video)
    assert ai.autocaption_pending(db)["done"] == 0


def test_mcp_write_captions_auto_find_and_audit(
    owner_client: Any, db: Session, sample_video: Path, fake_ai: FakeMessages
) -> None:
    from tests.test_content_api import upload
    from tests.test_mcp import agent

    client, h, o = owner_client
    m = upload(client, h, sample_video)
    pid = client.post(
        "/api/v1/posts", json={"media_ids": [m["id"]], "title_internal": "Budget"}, headers=h
    ).json()["id"]
    mcp = Mcp(client, agent(db, o))
    out = mcp.call("write_captions", post=pid, auto=True)
    assert out["chars"]["youtube"]
    found = mcp.call("find", text="Budget")
    assert found["posts"][0]["post"] and found["posts"][0]["title"] == "Budget"
    entries = mcp.call("audit", action="post.")["entries"]
    assert any(e["action"] == "post.created" for e in entries)
    r = client.post(
        f"/api/v1/posts/{pid}/captions/ai", json={"platforms": ["tiktok"], "save": False}, headers=h
    )
    assert r.status_code == 200 and list(r.json()["captions"]) == ["tiktok"]


# --- notifications -------------------------------------------------------------------------------
@pytest.fixture
def public_dns(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services import imports

    monkeypatch.setattr(imports, "resolve", lambda host: [PUBLIC_IP])


def test_channel_validation(db: Session, ws: Workspace) -> None:
    for kind, target, code in [
        ("slack", "https://example.com/services/x", "bad_slack_url"),
        ("discord", "https://discord.com/other", "bad_discord_url"),
        ("webhook", "http://example.com/hook", "bad_url"),
        ("webhook", "https://u:p@example.com/hook", "bad_url"),
        ("email", "not-an-email", "bad_email"),
    ]:
        with pytest.raises(Problem) as ei:
            notify.create_channel(db, ws, kind, "x", target, [], ACTOR)
        assert ei.value.code == code
    with pytest.raises(Problem) as ei:
        notify.create_channel(db, ws, "email", "x", "a@b.co", ["nope"], ACTOR)
    assert ei.value.code == "bad_event"


def test_alerts_fan_out_to_slack_discord_and_signed_webhook(
    db: Session, ws: Workspace, public_dns: None
) -> None:
    notify.create_channel(
        db, ws, "slack", "Slack", "https://hooks.slack.com/services/T/B/x", [], ACTOR
    )
    notify.create_channel(
        db,
        ws,
        "discord",
        "Discord",
        "https://discord.com/api/webhooks/1/abc",
        ["coverage_short"],
        ACTOR,
    )
    hook, secret = notify.create_channel(
        db, ws, "webhook", "Mine", "https://hooks.example.com/pp", ["runway_low"], ACTOR
    )
    assert secret and len(secret) > 20
    with respx.mock(assert_all_called=False) as m:
        slack = m.post(f"https://{PUBLIC_IP}/services/T/B/x").respond(200, text="ok")
        disc = m.post(f"https://{PUBLIC_IP}/api/webhooks/1/abc").respond(204)
        wh = m.post(f"https://{PUBLIC_IP}/pp").respond(200)
        alerts.alert(db, ws, "coverage_short", "2 days short", "Tue: tiktok 2/3")
        alerts.alert(db, ws, "runway_low", "Running low", "tiktok: 1 day")
    assert slack.call_count == 2 and disc.call_count == 1 and wh.call_count == 1
    sreq = slack.calls[0].request
    assert sreq.headers["host"] == "hooks.slack.com"  # pinned IP, original Host
    assert json.loads(sreq.content)["text"].startswith("*2 days short*")
    assert json.loads(disc.calls[0].request.content)["allowed_mentions"] == {"parse": []}
    wreq = wh.calls[0].request
    body = json.loads(wreq.content)
    assert body["event"] == "runway_low" and wreq.headers["x-postpilot-event"] == "runway_low"
    assert notify.verify_signature(secret, wreq.headers["x-postpilot-signature"], wreq.content)
    assert not notify.verify_signature("wrong", wreq.headers["x-postpilot-signature"], wreq.content)
    db.refresh(hook)
    assert hook.last_sent_at is not None and hook.last_error is None


def test_test_send_reports_failures_and_blocks_private_targets(
    db: Session, ws: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.services import imports

    ch, _ = notify.create_channel(db, ws, "webhook", "x", "https://hooks.example.com/a", [], ACTOR)
    monkeypatch.setattr(imports, "resolve", lambda host: ["10.0.0.7"])
    res = notify.test_send(db, ws, ch)
    assert not res["ok"] and "private" in res["error"]
    monkeypatch.setattr(imports, "resolve", lambda host: [PUBLIC_IP])
    with respx.mock() as m:
        m.post(f"https://{PUBLIC_IP}/a").respond(500, text="boom")
        res = notify.test_send(db, ws, ch)
    assert not res["ok"] and "500" in res["error"]
    db.refresh(ch)
    assert ch.last_error and "500" in ch.last_error
    ec, _ = notify.create_channel(db, ws, "email", "ops", "ops@example.com", [], ACTOR)
    assert notify.test_send(db, ws, ec) == {"ok": True}


# --- approvals and library -----------------------------------------------------------------------
def test_approval_flow_and_library(owner_client: Any, db: Session, sample_video: Path) -> None:
    from tests.test_content_api import upload

    client, h, o = owner_client
    V1 = "/api/v1"
    r = client.patch(
        f"{V1}/workspaces/{o.workspace_id}", json={"approval_required": True}, headers=h
    )
    assert r.status_code == 200, r.text
    m = upload(client, h, sample_video)
    pid = client.post(
        f"{V1}/posts", json={"media_ids": [m["id"]], "title_internal": "Needs OK"}, headers=h
    ).json()["id"]
    assert [p["id"] for p in client.get(f"{V1}/approvals", headers=h).json()] == [pid]
    r = client.post(f"{V1}/posts/{pid}/reject", json={"reason": "Wrong logo"}, headers=h)
    assert r.json()["rejected_reason"] == "Wrong logo"
    assert client.get(f"{V1}/approvals", headers=h).json()[0]["rejected_reason"] == "Wrong logo"
    client.post(f"{V1}/posts/{pid}/approve", headers=h)
    assert client.get(f"{V1}/approvals", headers=h).json() == []

    r = client.post(
        f"{V1}/hashtag-groups",
        json={"name": "money", "tags": ["#Money", "money", "saving tips"]},
        headers=h,
    )
    assert r.status_code == 201 and r.json()["tags"] == ["Money", "savingtips"]
    assert client.post(f"{V1}/hashtag-groups", json={"name": "money"}, headers=h).status_code == 409
    r = client.post(
        f"{V1}/caption-templates",
        json={"name": "CTA", "body": "{title}\n\nSave it!", "platform": "instagram"},
        headers=h,
    )
    tid = r.json()["id"]
    r = client.put(f"{V1}/caption-templates/{tid}", json={"name": "CTA", "body": "New"}, headers=h)
    assert r.json()["body"] == "New"
    assert client.delete(f"{V1}/caption-templates/{tid}", headers=h).status_code == 204
    r = client.post(
        f"{V1}/notification-channels",
        json={"kind": "webhook", "name": "w", "target": "https://h.example.com/x"},
        headers=h,
    )
    assert r.status_code == 201 and r.json()["secret"]
    assert client.get(f"{V1}/notification-channels", headers=h).json()[0]["secret"] is None


def test_reject_cancels_scheduled_publications(
    db: Session, ws: Workspace, sample_video: Path
) -> None:
    from datetime import timedelta

    from app.core.timeutil import utcnow
    from app.services import accounts, publisher

    acct = accounts.create_demo_account(db, ws, "youtube", ACTOR)
    post = new_post(db, ws, sample_video)
    publisher.upsert_publications(db, post, [acct], utcnow() + timedelta(days=1))
    db.commit()
    posts.reject(db, post, ACTOR, "nope")
    pub = db.scalar(select(Publication).where(Publication.post_id == post.id))
    assert pub is not None and pub.state == PubState.CANCELED and post.approved_at is None


# --- OAuth 2.1 -----------------------------------------------------------------------------------
def _pkce() -> tuple[str, str]:
    verifier = base64.urlsafe_b64encode(uuid.uuid4().bytes * 2).rstrip(b"=").decode()
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    )
    return verifier, challenge


def test_oauth_connector_flow(owner_client: Any, db: Session) -> None:
    client, h, _ = owner_client
    r = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert r.status_code == 401
    assert "resource_metadata=" in r.headers["www-authenticate"]
    prm = client.get("/.well-known/oauth-protected-resource").json()
    assert prm["resource"].endswith("/mcp")
    meta = client.get("/.well-known/oauth-authorization-server").json()
    assert meta["code_challenge_methods_supported"] == ["S256"]
    assert meta["authorization_endpoint"].endswith("/authorize")

    bad = client.post("/oauth2/register", json={"redirect_uris": ["http://evil.example/cb"]})
    assert bad.status_code == 400 and bad.json()["error"] == "invalid_redirect_uri"
    cb = "https://claude.ai/api/mcp/auth_callback"
    reg = client.post("/oauth2/register", json={"client_name": "Claude", "redirect_uris": [cb]})
    assert reg.status_code == 201
    cid = reg.json()["client_id"]

    consent = client.get(f"/api/v1/oauth2/consent?client_id={cid}&redirect_uri={cb}", headers=h)
    assert consent.json()["client_name"] == "Claude"
    verifier, challenge = _pkce()
    body = {
        "client_id": cid,
        "redirect_uri": cb,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "state": "xyz",
        "approve": True,
    }
    to = client.post("/api/v1/oauth2/authorize", json=body, headers=h).json()["redirect_to"]
    q = parse_qs(urlparse(to).query)
    assert to.startswith(cb) and q["state"] == ["xyz"]
    code = q["code"][0]

    def tok(**form: str) -> httpx.Response:
        return client.post("/oauth2/token", data={"client_id": cid, **form})

    assert (
        tok(
            grant_type="authorization_code", code=code, redirect_uri=cb, code_verifier="wrong" * 10
        ).json()["error"]
        == "invalid_grant"
    )
    t1 = tok(grant_type="authorization_code", code=code, redirect_uri=cb, code_verifier=verifier)
    assert t1.status_code == 200, t1.text
    t1j = t1.json()
    assert t1j["token_type"] == "Bearer" and t1j["expires_in"] == 3600
    assert (
        tok(
            grant_type="authorization_code", code=code, redirect_uri=cb, code_verifier=verifier
        ).json()["error"]
        == "invalid_grant"
    )  # single use

    m = Mcp(client, t1j["access_token"])
    assert m.call("status")["mode"] == "dry_run"

    t2 = tok(grant_type="refresh_token", refresh_token=t1j["refresh_token"]).json()
    assert t2["access_token"] != t1j["access_token"]
    old = client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        headers={"Authorization": f"Bearer {t1j['access_token']}", "Accept": ACCEPT},
    )
    assert old.status_code == 401  # rotated away
    # Reusing the old refresh token is treated as theft: the whole grant is revoked.
    assert tok(grant_type="refresh_token", refresh_token=t1j["refresh_token"]).status_code == 400
    assert tok(grant_type="refresh_token", refresh_token=t2["refresh_token"]).status_code == 400

    deny = client.post("/api/v1/oauth2/authorize", json={**body, "approve": False}, headers=h)
    assert "error=access_denied" in deny.json()["redirect_to"]


def test_ai_for_compose_media_saves_nothing(
    owner_client: Any, db: Session, sample_video: Path, fake_ai: FakeMessages
) -> None:
    from tests.test_content_api import upload

    client, h, _ = owner_client
    m = upload(client, h, sample_video)
    r = client.post(
        "/api/v1/ai/captions",
        json={"media_ids": [m["id"]], "title": "Budget", "platforms": ["youtube"]},
        headers=h,
    )
    assert r.status_code == 200, r.text
    assert list(r.json()["captions"]) == ["youtube"]
    assert "Working title: Budget" in fake_ai.calls[0]["messages"][0]["content"][-1]["text"]
    assert client.get("/api/v1/posts", headers=h).json() == []
