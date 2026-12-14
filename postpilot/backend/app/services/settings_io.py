"""Export / import a workspace's setup as JSON (queues, rules, library, voice, settings).

Not exported: posts, media, accounts' tokens and notification targets (webhook URLs are secrets).
Import merges by name: queues, evergreen rules, templates and hashtag groups with the same name are
updated, others are created; nothing is deleted. Offsets keyed by account id are dropped (ids
differ between installs); platform offsets are kept.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import Problem
from app.db.models import (
    CaptionTemplate,
    HashtagGroup,
    NotificationChannel,
    Queue,
    SocialAccount,
    Workspace,
)
from app.services import audit, evergreen, library, scheduling

VERSION = 1
WS_FIELDS = (
    "timezone",
    "approval_required",
    "guardrails",
    "brand_voice",
    "media_settings",
    "analytics_settings",
)
PLATFORMS = ("youtube", "instagram", "tiktok")


def export(db: Session, ws: Workspace) -> dict[str, Any]:
    queues = list(db.scalars(select(Queue).where(Queue.workspace_id == ws.id)))
    return {
        "postpilot_settings": VERSION,
        "workspace": {"name": ws.name, **{k: getattr(ws, k) for k in WS_FIELDS}},
        "queues": [
            {
                "name": q.name,
                "timezone": q.timezone,
                "paused": q.paused,
                "is_default": q.is_default,
                "offsets": {k: v for k, v in (q.offsets or {}).items() if k in PLATFORMS},
                "slots": [[s.weekday, s.local_time] for s in q.slots],
            }
            for q in queues
        ],
        "evergreen_rules": [
            {k: getattr(r, k) for k in evergreen.FIELDS} for r in evergreen.list_rules(db, ws)
        ],
        "caption_templates": [
            {
                "name": t.name,
                "platform": t.platform,
                "body": t.body,
                "first_comment": t.first_comment,
            }
            for t in library.list_items(db, ws, CaptionTemplate)
        ],
        "hashtag_groups": [
            {"name": g.name, "tags": g.tags} for g in library.list_items(db, ws, HashtagGroup)
        ],
        "notification_channels": [
            {"kind": c.kind, "name": c.name, "events": c.events, "note": "target not exported"}
            for c in db.scalars(
                select(NotificationChannel).where(NotificationChannel.workspace_id == ws.id)
            )
        ],
        "accounts": [
            {
                "platform": a.platform,
                "handle": a.handle,
                "daily_minimum": a.daily_minimum,
                "warn_above": a.warn_above,
                "timezone": a.timezone,
            }
            for a in db.scalars(select(SocialAccount).where(SocialAccount.workspace_id == ws.id))
        ],
    }


def import_(db: Session, ws: Workspace, data: dict[str, Any], actor: audit.Actor) -> dict[str, int]:
    if data.get("postpilot_settings") != VERSION:
        raise Problem(422, "bad_settings_file", "Not a PostPilot settings export (version 1)")
    out = {
        "queues": 0,
        "evergreen_rules": 0,
        "caption_templates": 0,
        "hashtag_groups": 0,
        "accounts": 0,
    }
    w = data.get("workspace") or {}
    if w.get("timezone"):
        from app.services.workspaces import validate_timezone

        validate_timezone(w["timezone"])
    for k in WS_FIELDS:
        if k in w and w[k] is not None:
            setattr(ws, k, w[k])
    existing = {q.name: q for q in db.scalars(select(Queue).where(Queue.workspace_id == ws.id))}
    for qd in data.get("queues") or []:
        q = existing.get(qd["name"])
        if q is None and qd.get("is_default"):
            q = scheduling.ensure_default_queue(db, ws)
        if q is None:
            q = Queue(workspace_id=ws.id, name=str(qd["name"])[:120], offsets={})
            db.add(q)
            db.flush()
            db.refresh(q)
        slots = [(int(s[0]), str(s[1])) for s in qd.get("slots") or []]
        scheduling.update_queue(
            db,
            ws,
            q,
            actor,
            timezone=qd.get("timezone"),
            paused=qd.get("paused"),
            offsets={k: int(v) for k, v in (qd.get("offsets") or {}).items() if k in PLATFORMS},
            slots=slots or None,
        )
        out["queues"] += 1
    rules = {r.name: r for r in evergreen.list_rules(db, ws)}
    for rd in data.get("evergreen_rules") or []:
        rd = {k: v for k, v in rd.items() if k in evergreen.FIELDS}
        if rd.get("name") in rules:
            evergreen.update_rule(db, ws, rules[rd["name"]], rd, actor)
        else:
            evergreen.create_rule(db, ws, rd, actor)
        out["evergreen_rules"] += 1
    tpls = {t.name: t for t in library.list_items(db, ws, CaptionTemplate)}
    for item in data.get("caption_templates") or []:
        vals = {f: item[f] for f in ("name", "platform", "body", "first_comment") if f in item}
        library.save(db, ws, CaptionTemplate, vals, actor, tpls.get(str(vals.get("name"))))
        out["caption_templates"] += 1
    groups = {g.name: g for g in library.list_items(db, ws, HashtagGroup)}
    for item in data.get("hashtag_groups") or []:
        vals = {f: item[f] for f in ("name", "tags") if f in item}
        library.save(db, ws, HashtagGroup, vals, actor, groups.get(str(vals.get("name"))))
        out["hashtag_groups"] += 1
    by_key = {
        (a.platform, a.handle): a
        for a in db.scalars(select(SocialAccount).where(SocialAccount.workspace_id == ws.id))
    }
    for ad in data.get("accounts") or []:
        a = by_key.get((ad.get("platform"), ad.get("handle")))
        if a is not None:
            a.daily_minimum = int(ad.get("daily_minimum", a.daily_minimum))
            a.warn_above = int(ad.get("warn_above", a.warn_above))
            if ad.get("timezone"):
                a.timezone = ad["timezone"]
            out["accounts"] += 1
    audit.record(
        db,
        actor,
        "workspace.settings_imported",
        workspace_id=ws.id,
        entity_type="workspace",
        entity_id=str(ws.id),
        after=out,
    )
    db.commit()
    return out
