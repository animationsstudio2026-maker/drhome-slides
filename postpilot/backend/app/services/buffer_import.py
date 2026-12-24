"""Move from Buffer: import queued/scheduled posts from Buffer's API or a CSV export.

Sources
- **API**: a Buffer access token. Reads your profiles and their pending updates through Buffer's
  REST API (`/1/profiles.json`, `/1/profiles/{id}/updates/pending.json`). Only YouTube, Instagram
  and TikTok profiles are imported; others are listed as skipped.
- **CSV**: any CSV with a text column and a media URL column, plus optional time and
  platform/profile columns. Header names are matched loosely (Buffer's export, Later, Hootsuite
  and hand-made sheets all work).

Every item becomes a PostPilot post (media downloaded through the SSRF-guarded URL importer).
Items with a future time are scheduled at that time on the matching account; the rest go to the
backlog, where the queue and the daily minimum pick them up. `preview=True` parses only.
"""

from __future__ import annotations

import csv
import io
import re
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import httpx
from sqlalchemy.orm import Session

from app.core.errors import Problem
from app.core.logging import get_logger
from app.core.timeutil import ensure_utc, utcnow
from app.db.models import AccountStatus, SocialAccount, Workspace
from app.services import audit, imports, posts, scheduling

log = get_logger(__name__)
BUFFER_API = "https://api.bufferapp.com/1"
PLATFORMS = ("youtube", "instagram", "tiktok")


@dataclass
class Item:
    text: str
    media: list[str]
    platforms: list[str]
    at: datetime | None = None
    title: str | None = None
    source: str = ""
    problems: list[str] = field(default_factory=list)


def _platform(value: str) -> str | None:
    v = value.lower()
    for p in PLATFORMS:
        if p in v:
            return p
    if "shorts" in v or v == "yt":
        return "youtube"
    if v in ("ig", "insta", "reels"):
        return "instagram"
    if v == "tt":
        return "tiktok"
    return None


def _time(value: str, tz: str) -> datetime | None:
    value = value.strip()
    if not value:
        return None
    if value.isdigit():
        return datetime.fromtimestamp(int(value), UTC)
    from zoneinfo import ZoneInfo

    for fmt in (
        None,
        "%Y-%m-%d %H:%M",
        "%Y-%m-%d %H:%M:%S",
        "%m/%d/%Y %H:%M",
        "%d/%m/%Y %H:%M",
        "%Y-%m-%d %I:%M %p",
        "%m/%d/%Y %I:%M %p",
        "%b %d, %Y %I:%M %p",
    ):
        try:
            dt = datetime.fromisoformat(value) if fmt is None else datetime.strptime(value, fmt)
        except ValueError:
            continue
        return ensure_utc(dt) if dt.tzinfo else dt.replace(tzinfo=ZoneInfo(tz)).astimezone(UTC)
    return None


_COLS = {
    "text": ("text", "caption", "message", "content", "post text", "body", "description"),
    "media": (
        "media",
        "media url",
        "media urls",
        "video",
        "video url",
        "image",
        "image url",
        "photo url",
        "attachment",
        "link",
        "url",
    ),
    "time": (
        "scheduled at",
        "scheduled",
        "due at",
        "date",
        "time",
        "publish at",
        "post at",
        "scheduled time",
        "datetime",
    ),
    "platform": ("platform", "profile", "channel", "service", "network", "social network"),
    "title": ("title", "video title", "youtube title"),
}


def _find(headers: list[str], key: str) -> str | None:
    norm = {re.sub(r"[^a-z ]", "", h.lower()).strip(): h for h in headers}
    for want in _COLS[key]:
        if want in norm:
            return norm[want]
    for want in _COLS[key]:  # contains, e.g. "Image URL 1"
        for n, h in norm.items():
            if want in n:
                return h
    return None


def parse_csv(raw: str, tz: str, default_platforms: list[str] | None = None) -> list[Item]:
    reader = csv.DictReader(io.StringIO(raw.lstrip("﻿")))
    headers = list(reader.fieldnames or [])
    tcol, ccol = _find(headers, "text"), _find(headers, "time")
    pcol, title_col = _find(headers, "platform"), _find(headers, "title")
    media_cols = [
        h
        for h in headers
        if any(w in h.lower() for w in ("media", "video", "image", "photo", "attachment"))
    ]
    if not media_cols and _find(headers, "media"):
        media_cols = [str(_find(headers, "media"))]
    if tcol is None and not media_cols:
        raise Problem(
            422,
            "csv_unrecognized",
            "Couldn't find a text or media column",
            hint="Name columns e.g. Text, Media URL, Scheduled At, Platform.",
        )
    items: list[Item] = []
    for n, row in enumerate(reader, start=2):
        urls: list[str] = []
        for c in media_cols:
            urls += [u for u in re.split(r"[\s,|]+", row.get(c) or "") if u.startswith("http")]
        plat = _platform(row.get(pcol) or "") if pcol else None
        it = Item(
            text=(row.get(tcol) or "").strip() if tcol else "",
            media=urls,
            platforms=[plat] if plat else list(default_platforms or PLATFORMS),
            at=_time(row.get(ccol) or "", tz) if ccol else None,
            title=(row.get(title_col) or "").strip() or None if title_col else None,
            source=f"row {n}",
        )
        if pcol and (row.get(pcol) or "").strip() and not plat:
            it.problems.append(f"platform '{row.get(pcol)}' isn't supported")
            it.platforms = []  # never fall back to "everywhere" for another network's post
        if not urls:
            it.problems.append("no media URL (PostPilot posts videos and images)")
        items.append(it)
    return items


def fetch_buffer(token: str, client: httpx.Client | None = None) -> tuple[list[Item], list[str]]:
    """Pending updates from every supported Buffer profile; returns (items, skipped notes)."""
    c = client or httpx.Client(timeout=30.0)
    h = {"Authorization": f"Bearer {token}"}

    def get(path: str, **params: Any) -> Any:
        r = c.get(f"{BUFFER_API}{path}", headers=h, params=params)
        if r.status_code in (401, 403):
            raise Problem(
                400,
                "buffer_auth",
                "Buffer rejected the access token",
                hint="Create a token in Buffer (Settings → Apps / API) or use CSV.",
            )
        if r.status_code >= 400:
            raise Problem(502, "buffer_error", f"Buffer answered {r.status_code}")
        return r.json()

    items: list[Item] = []
    skipped: list[str] = []
    for prof in get("/profiles.json"):
        service = str(prof.get("service") or prof.get("service_type") or "")
        plat = _platform(service)
        name = prof.get("formatted_username") or prof.get("service_username") or service
        if plat is None:
            skipped.append(f"{service} @{name}: not supported by PostPilot")
            continue
        page = 1
        while True:
            data = get(f"/profiles/{prof['id']}/updates/pending.json", page=page, count=100)
            ups = data.get("updates") or []
            for u in ups:
                m = u.get("media") or {}
                urls = [
                    x
                    for x in (
                        (m.get("video") or {}).get("details", {}).get("location")
                        if isinstance(m.get("video"), dict)
                        else None,
                        m.get("video") if isinstance(m.get("video"), str) else None,
                        m.get("picture"),
                        m.get("link") if m.get("picture") is None else None,
                    )
                    if isinstance(x, str) and x.startswith("http")
                ]
                urls += [
                    e.get("picture")
                    for e in u.get("extra_media") or []
                    if isinstance(e.get("picture"), str)
                ]
                it = Item(
                    text=u.get("text") or "",
                    media=urls,
                    platforms=[plat],
                    at=datetime.fromtimestamp(int(u["due_at"]), UTC) if u.get("due_at") else None,
                    title=(m.get("title") or None),
                    source=f"buffer {plat} @{name}",
                )
                if not urls:
                    it.problems.append("no media")
                items.append(it)
            total = int(data.get("total") or 0)
            if not ups or page * 100 >= total:
                break
            page += 1
    return items, skipped


def _accounts(db: Session, ws: Workspace) -> dict[str, SocialAccount]:
    out: dict[str, SocialAccount] = {}
    for a in scheduling.active_accounts(db, ws):
        if a.status == AccountStatus.ACTIVE:
            out.setdefault(a.platform, a)
    return out


def apply(
    db: Session,
    ws: Workspace,
    items: list[Item],
    actor: audit.Actor,
    *,
    preview: bool = False,
    user_id: uuid.UUID | None = None,
) -> dict[str, Any]:
    accts = _accounts(db, ws)
    report: dict[str, Any] = {
        "created": 0,
        "scheduled": 0,
        "backlog": 0,
        "skipped": [],
        "preview": [] if preview else None,
    }
    batch = scheduling.new_batch_id()
    now = utcnow()
    for it in items:
        if it.problems and (not it.media or not it.platforms):
            report["skipped"].append({"source": it.source, "why": "; ".join(it.problems)})
            continue
        targets = [p for p in it.platforms if p in accts]
        if not targets:
            report["skipped"].append(
                {"source": it.source, "why": f"no connected {'/'.join(it.platforms)} account"}
            )
            continue
        future = it.at is not None and it.at > now
        if preview:
            report["preview"].append(
                {
                    "source": it.source,
                    "platforms": targets,
                    "at": it.at.isoformat() if future and it.at else None,
                    "media": len(it.media),
                    "text": it.text[:80],
                }
            )
            continue
        try:
            media = [
                imports.import_url(db, ws, u, actor, created_by=user_id, source="buffer")
                for u in it.media[:10]
            ]
            variants = {
                p: {
                    "caption": it.text,
                    "title": (it.title or it.text.split("\n")[0])[:100] if p == "youtube" else None,
                }
                for p in targets
            }
            post, _ = posts.create_post(
                db,
                ws,
                actor,
                media_ids=[m.id for m in media],
                variants=variants,
                title_internal=it.title,
                source="api",
                created_by=user_id,
                batch_id=batch,
            )
        except Problem as exc:
            db.rollback()
            report["skipped"].append({"source": it.source, "why": exc.detail})
            continue
        report["created"] += 1
        if future and it.at is not None:
            plan = scheduling.plan_at(db, ws, [post], [accts[p] for p in targets], it.at)
            scheduling.commit(db, ws, plan, actor, batch_id=batch)
            db.commit()
            report["scheduled"] += 1
        else:
            report["backlog"] += 1
    if not preview:
        report["batch"] = batch
        audit.record(
            db,
            actor,
            "import.buffer",
            workspace_id=ws.id,
            entity_type="batch",
            entity_id=batch,
            after={k: report[k] for k in ("created", "scheduled", "backlog")},
        )
        db.commit()
    return report
