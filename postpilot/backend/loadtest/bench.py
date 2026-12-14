"""Load benchmark: seed 1,000 accounts x 100 queued items, then measure

- the dispatcher tick with 1,000 due items (target < 1 s; enqueueing to Redis stubbed out), and
- the calendar API for a busy workspace week (target p95 < 300 ms), in-process.

Usage (Postgres recommended; the database must be empty or already seeded by this script):
    DATABASE_URL=postgresql+psycopg://... .venv/bin/python -m loadtest.bench [--accounts 1000]
Writes a JSON summary to stdout. See LOAD_TEST.md for the last report.
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import subprocess
import sys
import time
import uuid
from datetime import timedelta
from typing import Any

from sqlalchemy import func, insert, select

PLATFORMS = ("youtube", "instagram", "tiktok")


def seed(accounts: int, per_account: int, due: int, workspaces: int) -> dict[str, Any]:
    from app.core.ids import uuid7
    from app.core.timeutil import utcnow
    from app.db.models import (
        Membership,
        Post,
        Publication,
        SocialAccount,
        TokenKind,
        User,
        Workspace,
    )
    from app.db.session import get_sessionmaker
    from app.services.tokens import create_token

    with get_sessionmaker()() as db:
        if db.scalar(select(func.count()).select_from(Publication)):
            ws = db.scalar(select(Workspace).order_by(Workspace.created_at))
            user = db.scalar(select(User).order_by(User.created_at))
            assert ws and user
            raw, _ = create_token(db, user, ws, "bench", TokenKind.PERSONAL)
            db.commit()
            return {"workspace": str(ws.id), "token": raw, "seeded": False}
        now = utcnow()
        user = User(email="bench@example.com", password_hash="!")  # noqa: S106 - no login
        db.add(user)
        db.flush()
        ws_ids = []
        for i in range(workspaces):
            ws = Workspace(
                name=f"Bench {i}",
                slug=f"bench-{i}-{uuid.uuid4().hex[:6]}",
                timezone="America/Los_Angeles",
            )
            db.add(ws)
            db.flush()
            db.add(Membership(user_id=user.id, workspace_id=ws.id, role="owner"))
            ws_ids.append(ws.id)
        db.flush()
        acct_rows = []
        for a in range(accounts):
            acct_rows.append(
                {
                    "id": uuid7(),
                    "workspace_id": ws_ids[a % workspaces],
                    "platform": PLATFORMS[a % 3],
                    "external_id": f"ext{a}",
                    "handle": f"acct{a}",
                    "status": "active",
                    "mode": "dry_run",
                    "is_demo": True,
                    "scopes": [],
                    "platform_meta": {},
                    "autopilot_settings": {},
                    "daily_minimum": 3,
                    "warn_above": 5,
                }
            )
        db.execute(insert(SocialAccount), acct_rows)
        made = 0
        for chunk_start in range(0, accounts, 50):
            posts: list[dict[str, Any]] = []
            pubs: list[dict[str, Any]] = []
            for acct in acct_rows[chunk_start : chunk_start + 50]:
                for k in range(per_account):
                    pid = uuid7()
                    posts.append(
                        {
                            "id": pid,
                            "workspace_id": acct["workspace_id"],
                            "status": "scheduled",
                            "kind": "video",
                            "title_internal": f"post {k}",
                            "tags": [],
                            "approved_at": now,
                            "source": "api",
                        }
                    )
                    is_due = made < due
                    at = (
                        now - timedelta(minutes=5) if is_due else now + timedelta(hours=8 * (k + 1))
                    )
                    pubs.append(
                        {
                            "id": uuid7(),
                            "workspace_id": acct["workspace_id"],
                            "post_id": pid,
                            "social_account_id": acct["id"],
                            "platform": acct["platform"],
                            "generation": 0,
                            "scheduled_at": at,
                            "next_attempt_at": at,
                            "state": "scheduled",
                            "checkpoint": {},
                            "idempotency_key": uuid.uuid4().hex,
                            "dry_run": True,
                            "warnings": [],
                            "metrics": {},
                        }
                    )
                    made += 1
            db.execute(insert(Post), posts)
            db.execute(insert(Publication), pubs)
            db.commit()
        ws = db.get(Workspace, ws_ids[0])
        assert ws
        raw, _ = create_token(db, user, ws, "bench", TokenKind.PERSONAL)
        db.commit()
        if db.bind is not None and db.bind.dialect.name == "postgresql":
            # A bulk load leaves the planner without statistics until autovacuum runs; a live
            # database always has them, so refresh them before measuring.
            with db.bind.connect().execution_options(isolation_level="AUTOCOMMIT") as c:
                c.exec_driver_sql("ANALYZE")
        return {"workspace": str(ws.id), "token": raw, "seeded": True, "publications": made}


def bench_dispatcher(runs: int, due: int) -> dict[str, Any]:
    from app.services import publisher

    publisher.enqueue = lambda ids: None  # measure the DB work, not the broker
    times, counts = [], []
    for _ in range(runs):
        t = time.perf_counter()
        counts.append(publisher.dispatch_once(limit=due))
        times.append(time.perf_counter() - t)
    return {
        "due_found": counts[-1],
        "tick_s_median": round(statistics.median(times), 3),
        "tick_s_max": round(max(times), 3),
    }


def bench_calendar(token: str, n: int) -> dict[str, Any]:
    from fastapi.testclient import TestClient

    from app.core.timeutil import utcnow
    from app.main import create_app

    client = TestClient(create_app())
    start = utcnow()
    params = {"from": start.isoformat(), "to": (start + timedelta(days=7)).isoformat()}
    h = {"Authorization": f"Bearer {token}"}
    r = client.get("/api/v1/calendar", params=params, headers=h)
    assert r.status_code == 200, r.text
    items = len(r.json()["items"])
    lat = []
    for _ in range(n):
        t = time.perf_counter()
        client.get("/api/v1/calendar", params=params, headers=h)
        lat.append((time.perf_counter() - t) * 1000)
    lat.sort()
    return {
        "items_per_week": items,
        "p50_ms": round(lat[len(lat) // 2], 1),
        "p95_ms": round(lat[int(len(lat) * 0.95) - 1], 1),
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--accounts", type=int, default=1000)
    ap.add_argument("--per-account", type=int, default=100)
    ap.add_argument("--due", type=int, default=1000)
    ap.add_argument("--workspaces", type=int, default=10)
    ap.add_argument("--requests", type=int, default=100)
    a = ap.parse_args()
    os.environ.setdefault("APP_ENV", "dev")
    subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"], check=True, capture_output=True
    )
    t = time.perf_counter()
    s = seed(a.accounts, a.per_account, a.due, a.workspaces)
    seed_s = round(time.perf_counter() - t, 1)
    out = {
        "accounts": a.accounts,
        "queued_items": a.accounts * a.per_account,
        "seed_s": seed_s,
        "dispatcher": bench_dispatcher(5, a.due),
        "calendar": bench_calendar(s["token"], a.requests),
    }
    out["targets_met"] = out["dispatcher"]["tick_s_max"] < 1.0 and out["calendar"]["p95_ms"] < 300
    print(json.dumps(out, indent=2))


if __name__ == "__main__":
    main()
