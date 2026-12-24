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
    err = m.call("add_content", items=[{"url": "http://127.0.0.1/v.mp4"}])
    assert err["error"] == "url_not_allowed" and "hint" in err
    err = m.call("add_content", items=[{"title": "nothing"}])
    assert err["error"] == "media_required"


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


def test_one_call_fills_a_week_at_3_a_day_and_flags_a_short_day(
    owner_client, db: Session, sample_video: Path
) -> None:
    import time_machine

    from tests.test_schedule_api import MONDAY

    client, h, o = owner_client
    for p in ("youtube", "instagram", "tiktok"):
        client.post(f"/api/v1/accounts/connect/{p}", json={}, headers=h)
    media = upload(client, h, sample_video)
    m = Mcp(client, agent(db, o))
    with time_machine.travel(MONDAY, tick=False):  # Monday 05:00 in Los Angeles
        items = [{"media_id": media["id"], "title": f"Day {i + 1}"} for i in range(20)]
        batch = m.call("add_content", items=items)["batch"]

        prev = m.call("schedule", batch=batch, preview=True)
        assert prev["preview"] and prev["booked"] == 60 and "batch" not in prev

        out = m.call("schedule", batch=batch)  # the one call
        assert out["booked"] == 60 and out["batch"].startswith("b_")
        days = list(out["per_day"].values())
        assert days[:6] == [{"tiktok": 3, "instagram": 3, "youtube": 3}] * 6
        assert days[6] == {"tiktok": 2, "instagram": 2, "youtube": 2}  # 20 posts, not 21
        assert len(out["short_days"]) == 3 and all("2/3" in d for d in out["short_days"])
        assert len(json.dumps(out)) < 2048

        sched = m.call("get_schedule")
        assert len(sched["short"]) == 3 and sched["short"][0].startswith("Sun")
        assert set(next(iter(sched["days"].values())).values()) == {"3/3"}

        st = m.call("status")
        assert {r["planned"] for r in st["today"]} == {3}
        assert len(json.dumps(st)) < 2048

        q = m.call("set_queue")
        assert q["slots"]["Mon"] == ["07:30", "13:00", "18:30"]
        q = m.call("set_queue", daily_minimum={"tiktok": 2})
        tt = next(a for a in q["accounts"] if a["p"] == "tiktok")
        assert tt["min"] == 2
        assert len(m.call("get_schedule")["short"]) == 2  # TikTok's Sunday is now enough

        undo = m.call("change_post", action="undo", batch=out["batch"])
        assert undo["canceled"] == 60
        assert m.call("get_schedule")["short"]  # everything is short again
