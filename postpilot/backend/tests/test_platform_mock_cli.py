from __future__ import annotations

import json
from typing import Any

import pytest
from typer.testing import CliRunner

from app.cli import app as cli
from app.db import session as db_session
from app.platforms.base import (
    AccountInfo,
    MediaRef,
    Platform,
    PublishContext,
    RateLimitedError,
    TokenSet,
    TransientError,
)
from app.platforms.mock import MockAdapter
from app.platforms.registry import get_adapter
from tests.conftest import SessionLocal


def _ctx(
    options: dict[str, Any] | None = None,
    checkpoint: dict[str, Any] | None = None,
    key: str = "idem-0001-abcdefabcdef",
) -> PublishContext:
    return PublishContext(
        publication_id="p1",
        idempotency_key=key,
        tokens=TokenSet(access_token="t"),
        account=AccountInfo(external_id="x", handle="h"),
        media=[MediaRef(kind="video", path="/tmp/v.mp4")],
        title="t",
        caption="c",
        options=options or {},
        checkpoint=checkpoint or {},
        dry_run=True,
    )


def test_mock_publish_records_once_and_resumes_from_checkpoint() -> None:
    MockAdapter.reset()
    a = get_adapter("youtube", dry_run=True)
    saved: list[tuple[str, dict[str, Any]]] = []
    res = a.publish(_ctx(), lambda phase, data: saved.append((phase, data)))
    assert res.url and res.url.startswith("dryrun://youtube/")
    assert [p for p, _ in saved] == ["uploaded", "publish_requested", "published"]
    # a retry carrying the checkpoint does not publish again
    again = a.publish(_ctx(checkpoint={"remote_id": res.remote_id}), lambda *_: None)
    assert again.remote_id == res.remote_id
    assert MockAdapter.ledger["idem-0001-abcdefabcdef"] == 1


def test_mock_failure_scenarios() -> None:
    MockAdapter.reset()
    a = MockAdapter(Platform.TIKTOK)
    ctx = _ctx({"mock": {"fail": "transient", "times": 1}}, key="k2")
    with pytest.raises(TransientError):
        a.publish(ctx, lambda *_: None)
    assert a.publish(ctx, lambda *_: None).remote_id
    with pytest.raises(RateLimitedError) as ei:
        a.publish(_ctx({"mock": {"fail": "rate_limited"}}, key="k3"), lambda *_: None)
    assert ei.value.retry_at is not None
    assert a.post_comment(ctx, "r", "hi") is None  # TikTok: no first comment via API


def test_cli_create_owner_and_agent_token(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(db_session, "get_sessionmaker", lambda: SessionLocal)
    monkeypatch.setattr("app.cli.get_sessionmaker", lambda: SessionLocal)
    runner = CliRunner()
    r = runner.invoke(
        cli,
        [
            "--json",
            "create-owner",
            "--email",
            "me@example.com",
            "--password",
            "a-long-password",
            "--workspace",
            "Wealth",
        ],
    )
    assert r.exit_code == 0, r.output
    assert json.loads(r.output)["email"] == "me@example.com"
    r = runner.invoke(cli, ["--json", "create-agent-token", "me@example.com"])
    assert r.exit_code == 0, r.output
    out = json.loads(r.output)
    assert out["token"].startswith("pp_") and out["scopes"] == ["*"]
    r = runner.invoke(cli, ["--json", "gen-key"])
    assert len(json.loads(r.output)["key"]) == 44
