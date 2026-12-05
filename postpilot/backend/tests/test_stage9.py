"""Stage 9: settings export/import, Buffer importer, demo seed, calendar query count."""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from sqlalchemy import event, select
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from app.cli import app as cli
from app.core.timeutil import utcnow
from app.db.models import Post, Publication, PubState, Queue, Workspace
from app.services import (
    accounts,
    buffer_import,
    evergreen,
    imports,
    library,
    media,
    scheduling,
    settings_io,
)
from app.services.audit import Actor
from app.services.bootstrap import create_owner

ACTOR = Actor.system("test")


@pytest.fixture
def ws(db: Session) -> Workspace:
    _, w = create_owner(db, "s9@example.com", "correct-horse-battery")
    return w


# --- settings ------------------------------------------------------------------------------------
def test_settings_export_import_round_trip(db: Session, ws: Workspace) -> None:
    from app.db.models import CaptionTemplate, HashtagGroup

    acct = accounts.create_demo_account(db, ws, "tiktok", ACTOR)
    acct.daily_minimum = 5
    ws.brand_voice = {"tone": "calm"}
    q = scheduling.ensure_default_queue(db, ws)
    scheduling.update_queue(
        db, ws, q, ACTOR, slots=[(0, "08:15"), (2, "19:45")], offsets={"tiktok": 10}
    )
    evergreen.create_rule(db, ws, {"name": "Top", "min_percentile": 90}, ACTOR)
    library.save(db, ws, HashtagGroup, {"name": "money", "tags": ["money"]}, ACTOR)
    library.save(db, ws, CaptionTemplate, {"name": "CTA", "body": "Save it"}, ACTOR)
    db.commit()
    data = json.loads(json.dumps(settings_io.export(db, ws), default=str))
    assert data["queues"][0]["slots"] == [[0, "08:15"], [2, "19:45"]]

    _, other = create_owner(db, "s9b@example.com", "correct-horse-battery")
    other_acct = accounts.create_demo_account(db, other, "tiktok", ACTOR)
    other_acct.handle = acct.handle
    db.commit()
    out = settings_io.import_(db, other, data, ACTOR)
    assert out == {
        "queues": 1,
        "evergreen_rules": 1,
        "caption_templates": 1,
        "hashtag_groups": 1,
        "accounts": 1,
    }
    db.refresh(other)
    assert other.brand_voice == {"tone": "calm"}
    q2 = db.scalar(select(Queue).where(Queue.workspace_id == other.id))
    assert q2 is not None and scheduling.template(q2) == [(0, "08:15"), (2, "19:45")]
    db.refresh(other_acct)
    assert other_acct.daily_minimum == 5
    assert settings_io.import_(db, other, data, ACTOR)["evergreen_rules"] == 1  # merge, no dup
    assert len(evergreen.list_rules(db, other)) == 1


# --- Buffer --------------------------------------------------------------------------------------
@pytest.fixture
def fake_download(monkeypatch: pytest.MonkeyPatch, sample_video: Path) -> list[str]:
    got: list[str] = []

    def fake(db: Session, ws: Workspace, url: str, actor: Any, **kw: Any) -> Any:
        got.append(url)
        with sample_video.open("rb") as f:
            return media.ingest_stream(db, ws.id, f, url.rsplit("/", 1)[-1], "video/mp4", actor)

    monkeypatch.setattr(imports, "import_url", fake)
    return got


def test_buffer_csv_preview_then_import(
    db: Session, ws: Workspace, fake_download: list[str]
) -> None:
    accounts.create_demo_account(db, ws, "youtube", ACTOR)
    accounts.create_demo_account(db, ws, "tiktok", ACTOR)
    later = (utcnow() + timedelta(days=2)).astimezone().strftime("%Y-%m-%d %H:%M")
    csv = (
        "﻿Text,Media URL,Scheduled At,Profile\n"
        f'"Budget tip #fyp",https://cdn.example.com/a.mp4,{later},TikTok\n'
        '"Evergreen one",https://cdn.example.com/b.mp4,,YouTube Shorts\n'
        '"Tweet only",,,Twitter\n'
        '"LinkedIn video",https://cdn.example.com/c.mp4,,LinkedIn\n'
    )
    items = buffer_import.parse_csv(csv, "UTC")
    assert [i.platforms for i in items[:2]] == [["tiktok"], ["youtube"]]
    assert items[0].at is not None and items[1].at is None
    prev = buffer_import.apply(db, ws, items, ACTOR, preview=True)
    assert len(prev["preview"]) == 2 and len(prev["skipped"]) == 2 and not fake_download
    rep = buffer_import.apply(db, ws, items, ACTOR)
    assert (rep["created"], rep["scheduled"], rep["backlog"]) == (2, 1, 1)
    assert fake_download == ["https://cdn.example.com/a.mp4", "https://cdn.example.com/b.mp4"]
    pub = db.scalar(select(Publication).where(Publication.platform == "tiktok"))
    assert pub is not None and pub.state == PubState.SCHEDULED
    youtube_post = db.scalars(select(Post).order_by(Post.created_at)).all()[-1]
    yt = next(a for a in accounts.list_accounts(db, ws.id) if a.platform == "youtube")
    assert [p.id for p in scheduling.backlog(db, ws, yt)] == [youtube_post.id]


def test_buffer_api(db: Session, ws: Workspace, fake_download: list[str]) -> None:
    accounts.create_demo_account(db, ws, "instagram", ACTOR)
    due = int((utcnow() + timedelta(days=1)).timestamp())
    with respx.mock() as m:
        m.get(f"{buffer_import.BUFFER_API}/profiles.json").respond(
            200,
            json=[
                {"id": "p1", "service": "instagram", "formatted_username": "brand"},
                {"id": "p2", "service": "twitter", "formatted_username": "brand"},
            ],
        )
        m.get(f"{buffer_import.BUFFER_API}/profiles/p1/updates/pending.json").respond(
            200,
            json={
                "total": 1,
                "updates": [
                    {
                        "text": "Reel!",
                        "due_at": due,
                        "media": {"video": {"details": {"location": "https://v.example/r.mp4"}}},
                    }
                ],
            },
        )
        items, skipped = buffer_import.fetch_buffer("tok")
    assert len(items) == 1 and items[0].media == ["https://v.example/r.mp4"]
    assert skipped == ["twitter @brand: not supported by PostPilot"]
    assert buffer_import.apply(db, ws, items, ACTOR)["scheduled"] == 1
    with respx.mock() as m:
        m.get(f"{buffer_import.BUFFER_API}/profiles.json").mock(
            return_value=httpx.Response(401, json={"error": "nope"})
        )
        with pytest.raises(Exception, match="rejected"):
            buffer_import.fetch_buffer("bad")


def test_buffer_import_api_route(owner_client: Any, db: Session) -> None:
    client, h, _ = owner_client
    r = client.post(
        "/api/v1/import/buffer",
        json={"source": "csv", "csv": "Text,Media URL\nhi,https://x.example/a.mp4\n"},
        headers=h,
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["found"] == 1 and body["skipped"][0]["why"].startswith("no connected")


# --- demo seed and performance guards ------------------------------------------------------------
def test_seed_demo(db: Session) -> None:
    create_owner(db, "demo@example.com", "correct-horse-battery")
    r = CliRunner().invoke(cli, ["--json", "seed-demo", "--posts", "4"])
    assert r.exit_code == 0, r.output
    out = json.loads(r.output.strip().splitlines()[-1])
    assert out["posts"] == 4 and out["published_now"] == 3 and out["queued"] >= 3
    published = db.scalars(select(Publication).where(Publication.state == PubState.PUBLISHED))
    assert all(p.metrics.get("views") for p in published)


def test_calendar_query_count_does_not_grow_with_items(
    owner_client: Any, db: Session, sample_video: Path
) -> None:
    from app.db.session import get_engine

    client, h, o = owner_client
    for p in ("youtube", "instagram", "tiktok"):
        client.post(f"/api/v1/accounts/connect/{p}", json={}, headers=h)
    from tests.test_content_api import upload

    m = upload(client, h, sample_video)
    ids = [
        client.post("/api/v1/posts", json={"media_ids": [m["id"]]}, headers=h).json()["id"]
        for _ in range(8)
    ]
    client.post("/api/v1/schedule", json={"post_ids": ids}, headers=h)
    now = utcnow()
    params = {"from": now.isoformat(), "to": (now + timedelta(days=14)).isoformat()}
    count = {"n": 0}

    def on_exec(*_: Any) -> None:
        count["n"] += 1

    event.listen(get_engine(), "before_cursor_execute", on_exec)
    try:
        r = client.get("/api/v1/calendar", params=params, headers=h)
    finally:
        event.remove(get_engine(), "before_cursor_execute", on_exec)
    assert r.status_code == 200 and len(r.json()["items"]) >= 20
    assert count["n"] < 15, count["n"]  # constant: auth, items, labels, accounts, coverage
