"""JSON CLI: the same operations the MCP server exposes, for agents with a shell."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session
from typer.testing import CliRunner

from app.cli import app as cli
from app.services.bootstrap import create_owner

runner = CliRunner()


def run(*args: str, ok: bool = True) -> dict[str, Any]:
    r = runner.invoke(cli, ["--json", *args])
    if ok:
        assert r.exit_code == 0, r.output
    else:
        assert r.exit_code == 1, r.output
    out: dict[str, Any] = json.loads(r.output.strip().splitlines()[-1])
    return out


def test_push_and_post_now_inline(db: Session, sample_video: Path) -> None:
    create_owner(db, "me@example.com", "a-long-password")
    assert run("status")["today"] == []
    acct = run("demo-account", "youtube")
    assert acct["p"] == "youtube" and acct["demo"] is True
    assert run("accounts")["accounts"][0]["id"] == acct["id"]

    out = run(
        "push",
        str(sample_video),
        "--title",
        "Day 1",
        "--caption",
        "Save first",
        "--hashtags",
        "shorts,money",
        "--post-now",
        "--inline",
    )
    (res,) = out["results"]
    assert res["state"] == "published" and res["url"].startswith("dryrun://youtube/")
    post = run("post", out["created"][0]["post"])
    assert post["captions"]["youtube"]["title"] == "Day 1"
    assert post["captions"]["youtube"]["hashtags"] == ["shorts", "money"]

    st = run("status")
    assert st["today"][0]["done"] == 1 and st["today"][0]["short"] == 2


def test_post_now_twice_is_refused(db: Session, sample_video: Path) -> None:
    create_owner(db, "me@example.com", "a-long-password")
    run("demo-account", "youtube")
    out = run("push", str(sample_video), "--title", "x")
    ref = out["created"][0]["post"]
    assert run("post-now", ref, "--inline")["results"][0]["state"] == "published"
    err = run("post-now", ref, ok=False)
    assert err["error"] == "already_published"


def test_errors_are_json(db: Session) -> None:
    err = run("status", ok=False)
    assert err["error"] == "no_user" and "hint" in err
    create_owner(db, "me@example.com", "a-long-password")
    err = run("post", "abcdef1234", ok=False)
    assert err["error"] == "not_found"
    err = run("pub", "cancel", "abcdef1234", "abcdef9999", ok=False)
    assert err["error"] == "confirm_required"


def test_smoke_needs_a_real_account(db: Session) -> None:
    create_owner(db, "me@example.com", "a-long-password")
    run("demo-account", "youtube")
    err = run("smoke", "youtube", ok=False)
    assert err["error"] == "no_real_account" and "SETUP.md" in err["hint"]


def test_smoke_read_only(db: Session, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    from datetime import UTC, datetime, timedelta

    import respx

    from app.core.config import get_settings
    from app.platforms.base import AccountInfo, TokenSet
    from app.platforms.youtube import API
    from app.services import accounts as accounts_svc
    from app.services.audit import Actor

    monkeypatch.setenv("GOOGLE_CLIENT_ID", "id.apps.googleusercontent.com")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "s")
    get_settings.cache_clear()
    _, ws = create_owner(db, "me@example.com", "a-long-password")
    accounts_svc.upsert_connected(
        db,
        ws,
        "youtube",
        TokenSet(
            access_token="at",
            refresh_token="rt",
            access_expires_at=datetime.now(UTC) + timedelta(hours=1),
        ),
        AccountInfo(external_id="UCx", handle="@chan"),
        Actor.system(),
    )
    db.commit()
    with respx.mock() as m:
        m.get(f"{API}/channels").respond(
            200, json={"items": [{"id": "UCx", "snippet": {"customUrl": "@chan"}}]}
        )
        out = run("smoke", "youtube")
    assert out["auth"] == "ok" and out["account"] == {"id": "UCx", "handle": "@chan"}
    assert "upload" not in out
