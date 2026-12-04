"""MCP server at /mcp: bearer auth, tool list, and the add -> caption -> post_now flow."""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.db.models import TokenKind, User, Workspace
from app.services.tokens import create_token
from tests.conftest import Owner
from tests.test_content_api import demo_youtube, upload

ACCEPT = "application/json, text/event-stream"


class Mcp:
    def __init__(self, client: TestClient, raw: str) -> None:
        self.c = client
        self.h = {"Authorization": f"Bearer {raw}", "Accept": ACCEPT}
        self.n = 0

    def rpc(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        self.n += 1
        body = {"jsonrpc": "2.0", "id": self.n, "method": method, "params": params or {}}
        r = self.c.post("/mcp", json=body, headers=self.h)
        assert r.status_code == 200, r.text
        out: dict[str, Any] = r.json()
        assert "error" not in out, out
        return out["result"]

    def call(self, tool: str, **args: Any) -> dict[str, Any]:
        res = self.rpc("tools/call", {"name": tool, "arguments": args})
        assert not res.get("isError"), res
        data: dict[str, Any] = res["structuredContent"]
        return data


def agent(db: Session, o: Owner, scopes: list[str] | None = None) -> str:
    user = db.get(User, uuid.UUID(o.user_id))
    ws = db.get(Workspace, uuid.UUID(o.workspace_id))
    assert user and ws
    raw, _ = create_token(db, user, ws, "claude", kind=TokenKind.AGENT, scopes=scopes)
    db.commit()
    return raw


def test_requires_bearer_token(client: TestClient) -> None:
    r = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert r.status_code == 401 and "hint" in r.json()
    r = client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        headers={"Authorization": "Bearer pp_nope_nope", "Accept": ACCEPT},
    )
    assert r.status_code == 401


def test_initialize_and_tools(owner_client, db: Session) -> None:
    client, _, o = owner_client
    m = Mcp(client, agent(db, o))
    init = m.rpc(
        "initialize",
        {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "test", "version": "1"},
        },
    )
    assert init["serverInfo"]["name"] == "postpilot" and "status" in init["instructions"]
    names = {t["name"] for t in m.rpc("tools/list")["tools"]}
    assert {"status", "list_accounts", "add_content", "write_captions", "change_post"} <= names
    st = m.call("status")
    assert st["mode"] == "dry_run" and st["today"] == []
    assert len(json.dumps(st)) < 2048  # cheap for an agent to call often


def test_agent_flow_posts_in_dry_run(owner_client, db: Session, sample_video: Path) -> None:
    client, h, o = owner_client
    acct = demo_youtube(client, h)
    media = upload(client, h, sample_video)
    m = Mcp(client, agent(db, o))

    accts = m.call("list_accounts")["accounts"]
    assert accts[0]["p"] == "youtube" and accts[0]["demo"] is True

    created = m.call("add_content", items=[{"media_id": media["id"][-10:], "title": "Day 1"}])
    post = created["created"][0]["post"]
    assert len(post) == 10  # short ids keep replies small

    caps = m.call(
        "write_captions",
        post=post,
        captions={
            "youtube": {"title": "Money tip #1", "caption": "Save first", "hashtags": ["shorts"]}
        },
    )
    assert caps["chars"]["youtube"].endswith("/5000")

    res = m.call("change_post", action="post_now", posts=[post])["results"]
    assert res[0]["state"] == "published" and res[0]["url"].startswith("dryrun://youtube/")
    assert res[0]["dry"] is True

    got = m.call("get_post", post=post)
    assert got["captions"]["youtube"]["title"] == "Money tip #1"
    assert got["pubs"][0]["acct"] == acct["id"][-10:]

    st = m.call("status")
    row = st["today"][0]
    assert row["done"] == 1 and row["min"] == 3 and row["short"] == 2

    # The audit trail names the agent.
    audit = client.get("/api/v1/audit-log?action=post.publish_now", headers=h).json()["items"]
    assert audit[0]["actor_type"] == "agent" and audit[0]["actor_label"] == "agent:claude"


def test_errors_are_compact_and_actionable(owner_client, db: Session) -> None:
    client, _, o = owner_client
    m = Mcp(client, agent(db, o))
    err = m.call("get_post", post="0123456789")
    assert err["error"] == "not_found"
    err = m.call("change_post", action="explode", posts=["x"])
    assert err["error"] == "unknown_action"
    err = m.call("add_content", items=[{"url": "https://example.com/v.mp4"}])
    assert err["error"] == "url_import_not_ready" and "hint" in err


def test_scopes_limit_the_agent(owner_client, db: Session, sample_video: Path) -> None:
    client, h, o = owner_client
    demo_youtube(client, h)
    media = upload(client, h, sample_video)
    m = Mcp(client, agent(db, o, scopes=["content:read", "content:write"]))
    post = m.call("add_content", items=[{"media_id": media["id"]}])["created"][0]["post"]
    err = m.call("change_post", action="post_now", posts=[post])
    assert err["error"] == "forbidden"


def test_revoked_token_is_rejected(owner_client, db: Session) -> None:
    from datetime import UTC, datetime

    from app.core import security
    from app.db.models import ApiToken

    client, _, o = owner_client
    raw = agent(db, o)
    tok = db.query(ApiToken).filter_by(token_hash=security.sha256_hex(raw)).one()
    tok.revoked_at = datetime.now(UTC)
    db.commit()
    r = client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        headers={"Authorization": f"Bearer {raw}", "Accept": ACCEPT},
    )
    assert r.status_code == 401
