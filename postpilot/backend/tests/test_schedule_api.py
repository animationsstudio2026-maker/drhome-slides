"""REST: queues, schedule preview/commit, calendar, reschedule with If-Match, undo, dead letter."""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import time_machine

from app.domain.slots import to_utc
from tests.test_content_api import upload

V1 = "/api/v1"
LA = ZoneInfo("America/Los_Angeles")


def _next_monday() -> datetime:
    """05:00 Los Angeles on the coming Monday (sessions created now are still valid then)."""
    d = datetime.now(UTC).astimezone(LA).date() + timedelta(days=1)
    while d.weekday() != 0:
        d += timedelta(days=1)
    return to_utc(d, time(5, 0), LA)


MONDAY = _next_monday()
DAY0 = MONDAY.astimezone(LA).date()


def iso_day(d: date) -> str:
    return d.isoformat()


def setup(client, h, video: Path, n: int = 3) -> tuple[dict[str, str], list[str]]:  # type: ignore[no-untyped-def]
    accts = {}
    for p in ("youtube", "instagram", "tiktok"):
        r = client.post(f"{V1}/accounts/connect/{p}", json={}, headers=h)
        accts[p] = r.json()["account"]["id"]
    m = upload(client, h, video)
    ids = []
    for i in range(n):
        r = client.post(
            f"{V1}/posts", json={"media_ids": [m["id"]], "title_internal": f"P{i}"}, headers=h
        )
        ids.append(r.json()["id"])
    return accts, ids


@time_machine.travel(MONDAY, tick=False)
def test_queue_preview_commit_calendar_and_undo(owner_client, sample_video: Path) -> None:
    client, h, _ = owner_client
    accts, ids = setup(client, h, sample_video)
    (q,) = client.get(f"{V1}/queues", headers=h).json()
    assert q["is_default"] and len(q["slots"]) == 21 and len(q["accounts"]) == 3

    r = client.post(f"{V1}/schedule", json={"post_ids": ids, "preview": True}, headers=h)
    assert r.status_code == 200, r.text
    prev = r.json()
    assert prev["preview"] and len(prev["assignments"]) == 9 and prev["batch_id"] is None
    assert client.get(f"{V1}/publications", headers=h).json() == []

    r = client.post(f"{V1}/schedule", json={"post_ids": ids}, headers=h)
    done = r.json()
    assert done["batch_id"] and len(done["assignments"]) == 9
    assert [a["at"] for a in done["assignments"]] == [a["at"] for a in prev["assignments"]]

    cal = client.get(
        f"{V1}/calendar",
        params={
            "from": to_utc(DAY0, time(0), LA).isoformat(),
            "to": to_utc(DAY0 + timedelta(days=7), time(0), LA).isoformat(),
        },
        headers=h,
    ).json()
    assert cal["timezone"] == "America/Los_Angeles" and len(cal["items"]) == 9
    monday = [d for d in cal["days"] if d["day"] == iso_day(DAY0)]
    assert {d["planned"] for d in monday} == {3} and {d["short"] for d in monday} == {0}
    tuesday = [d for d in cal["days"] if d["day"] == iso_day(DAY0 + timedelta(days=1))]
    assert {d["short"] for d in tuesday} == {3}

    items = client.get(f"{V1}/queues/{q['id']}/items", headers=h).json()
    assert [i["label"] for i in items] == ["P0", "P1", "P2"]
    r = client.post(f"{V1}/queues/{q['id']}/reorder", json={"post_ids": [ids[2]]}, headers=h)
    assert [i["label"] for i in r.json()] == ["P2", "P0", "P1"]

    r = client.post(f"{V1}/batches/{done['batch_id']}/undo", headers=h)
    assert r.json() == {"canceled": 9, "kept": 0}
    assert client.get(f"{V1}/queues/{q['id']}/items", headers=h).json() == []


@time_machine.travel(MONDAY, tick=False)
def test_reschedule_uses_if_match(owner_client, sample_video: Path) -> None:
    client, h, _ = owner_client
    accts, ids = setup(client, h, sample_video, 1)
    at = (MONDAY + timedelta(days=1)).isoformat()
    r = client.post(
        f"{V1}/schedule",
        json={"post_ids": ids, "mode": "at", "at": at, "account_ids": [accts["tiktok"]]},
        headers=h,
    )
    assert len(r.json()["assignments"]) == 1
    (pub,) = client.get(f"{V1}/publications", headers=h).json()
    new = (MONDAY + timedelta(days=2)).isoformat()
    r = client.patch(
        f"{V1}/publications/{pub['id']}",
        json={"scheduled_at": new},
        headers={**h, "If-Match": '"1"'},
    )
    assert r.status_code == 412 and r.json()["code"] == "edit_conflict"
    r = client.patch(
        f"{V1}/publications/{pub['id']}",
        json={"scheduled_at": new},
        headers={**h, "If-Match": pub["etag"]},
    )
    assert r.status_code == 200, r.text
    got = datetime.fromisoformat(r.json()["scheduled_at"].replace("Z", "+00:00"))
    assert got == MONDAY + timedelta(days=2)
    assert r.headers["ETag"] == r.json()["etag"]
    r = client.patch(
        f"{V1}/publications/{pub['id']}",
        json={"scheduled_at": "2020-01-01T00:00:00Z"},
        headers=h,
    )
    assert r.status_code == 422


@time_machine.travel(MONDAY, tick=False)
def test_spread_and_custom_queue(owner_client, sample_video: Path) -> None:
    client, h, _ = owner_client
    accts, ids = setup(client, h, sample_video, 4)
    r = client.post(
        f"{V1}/schedule",
        json={
            "post_ids": ids,
            "mode": "spread",
            "start": (MONDAY + timedelta(days=1)).isoformat(),
            "end": (MONDAY + timedelta(days=2)).isoformat(),
            "account_ids": [accts["instagram"]],
            "min_gap_minutes": 120,
        },
        headers=h,
    )
    times = [a["at"] for a in r.json()["assignments"]]
    assert len(times) == 4 and times == sorted(times)

    r = client.post(
        f"{V1}/queues",
        json={
            "name": "Evening",
            "slots": [{"weekday": d, "time": "20:00"} for d in range(7)],
            "account_ids": [accts["youtube"]],
        },
        headers=h,
    )
    assert r.status_code == 201, r.text
    q = r.json()
    assert len(q["slots"]) == 7 and q["accounts"][0]["offset_minutes"] == 30
    r = client.patch(f"{V1}/queues/{q['id']}", json={"offsets": {"youtube": 0}}, headers=h)
    assert r.json()["accounts"][0]["offset_minutes"] == 0
    r = client.post(
        f"{V1}/schedule", json={"post_ids": ids[:2], "queue": "Evening"}, headers=h
    ).json()
    evening = [
        datetime.fromisoformat(a["at"].replace("Z", "+00:00")).astimezone(LA).strftime("%H:%M")
        for a in r["assignments"]
    ]
    assert evening == ["20:00", "20:00"]
    assert client.delete(f"{V1}/queues/{q['id']}", headers=h).status_code == 204
    (default,) = client.get(f"{V1}/queues", headers=h).json()
    assert client.delete(f"{V1}/queues/{default['id']}", headers=h).status_code == 409


def test_unapproved_posts_cannot_be_scheduled(owner_client, sample_video: Path) -> None:
    client, h, o = owner_client
    client.patch(f"{V1}/workspaces/{o.workspace_id}", json={"approval_required": True}, headers=h)
    _, ids = setup(client, h, sample_video, 1)
    r = client.post(f"{V1}/schedule", json={"post_ids": ids}, headers=h)
    assert r.status_code == 409 and r.json()["code"] == "post_not_approved"


def test_dead_letter_lists_failures(owner_client, sample_video: Path) -> None:
    client, h, _ = owner_client
    r = client.post(f"{V1}/accounts/connect/youtube", json={}, headers=h)
    acct = r.json()["account"]["id"]
    m = upload(client, h, sample_video)
    post = client.post(
        f"{V1}/posts",
        json={
            "media_ids": [m["id"]],
            "variants": {"youtube": {"options": {"mock": {"fail": "permanent"}}}},
        },
        headers=h,
    ).json()
    client.post(f"{V1}/posts/{post['id']}/publish-now", json={"account_ids": [acct]}, headers=h)
    (dead,) = client.get(f"{V1}/publications/dead-letter", headers=h).json()
    assert dead["state"] == "failed"
    audit = client.get(f"{V1}/audit-log?action=alert.", headers=h).json()["items"]
    assert audit[0]["action"] == "alert.publication_failed"
