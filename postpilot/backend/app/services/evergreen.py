"""Evergreen recycling: repost proven posts to fill days that are short of the daily minimum.

A post qualifies for an account when, under an active rule for that platform:
- it was published there and its metrics are mature (`maturity_days` old),
- it ranks in the top (100 - min_percentile)% of that account's mature posts by the rule's metric,
- nothing of it went out (or is scheduled) there within `cooldown_days`,
- it has been reposted fewer than `max_recycles` times there,
- and it can still be posted (media rules), and `only_marked` rules see only evergreen posts.

A repost is a new publication with the next `generation`, so the unique
(post, account, generation) key keeps every repost exactly-once. Media is never altered to look
new (DECISIONS.md: no evading duplicate detection).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.errors import Problem
from app.core.timeutil import ensure_utc, utcnow
from app.db.models import (
    ACTIVE_PUB_STATES,
    EvergreenRule,
    Post,
    Publication,
    PubState,
    SocialAccount,
    Workspace,
)
from app.services import audit

METRICS = ("views", "engagement", "likes", "shares", "saves")


@dataclass
class Candidate:
    post: Post
    source: Publication
    generation: int
    score: float
    percentile: int
    rule_id: uuid.UUID


def rules_for(db: Session, ws: Workspace, platform: str) -> list[EvergreenRule]:
    return [
        r
        for r in db.scalars(
            select(EvergreenRule).where(
                EvergreenRule.workspace_id == ws.id, EvergreenRule.active.is_(True)
            )
        )
        if not r.platforms or platform in r.platforms
    ]


def enabled(ws: Workspace) -> bool:
    return bool((ws.analytics_settings or {}).get("evergreen_fill"))


def candidates(
    db: Session, ws: Workspace, acct: SocialAccount, *, limit: int = 50
) -> list[Candidate]:
    from app.services.scheduling import compatible

    rules = rules_for(db, ws, acct.platform)
    if not rules:
        return []
    now = utcnow()
    pubs = list(
        db.scalars(
            select(Publication).where(
                Publication.social_account_id == acct.id,
                Publication.state == PubState.PUBLISHED,
                Publication.published_at.is_not(None),
            )
        )
    )
    # Per post: highest generation, latest activity (published or scheduled), active repost.
    gen_max: dict[uuid.UUID, int] = {
        pid: int(g or 0)
        for pid, g in db.execute(
            select(Publication.post_id, func.max(Publication.generation))
            .where(Publication.social_account_id == acct.id)
            .group_by(Publication.post_id)
        )
    }
    last_at: dict[uuid.UUID, Any] = {}
    busy: set[uuid.UUID] = set()
    for pid, at, state in db.execute(
        select(Publication.post_id, Publication.scheduled_at, Publication.state).where(
            Publication.social_account_id == acct.id
        )
    ):
        at = ensure_utc(at)
        if pid not in last_at or at > last_at[pid]:
            last_at[pid] = at
        if state in ACTIVE_PUB_STATES:
            busy.add(pid)
    out: dict[uuid.UUID, Candidate] = {}
    for rule in rules:
        metric = rule.metric if rule.metric in METRICS else "views"
        mature = [
            p
            for p in pubs
            if p.metrics
            and p.metrics.get(metric) is not None
            and now - ensure_utc(p.published_at) >= timedelta(days=rule.maturity_days)  # type: ignore[arg-type]
        ]
        if not mature:
            continue
        ranked = sorted(mature, key=lambda p: float(p.metrics.get(metric) or 0))
        n = len(ranked)
        best_source: dict[uuid.UUID, tuple[Publication, int]] = {}
        for i, p in enumerate(ranked):
            pct = round(100 * i / (n - 1)) if n > 1 else 100
            if pct < rule.min_percentile:
                continue
            prev = best_source.get(p.post_id)
            if prev is None or pct > prev[1]:
                best_source[p.post_id] = (p, pct)
        for pid, (src, pct) in best_source.items():
            if pid in busy:
                continue
            if now - last_at[pid] < timedelta(days=rule.cooldown_days):
                continue
            gen = gen_max.get(pid, 0)
            if rule.max_recycles is not None and gen >= rule.max_recycles:
                continue
            post = db.get(Post, pid)
            if post is None or (rule.only_marked and not post.evergreen_eligible):
                continue
            if post.approved_at is None or compatible(post, acct) is not None:
                continue
            if any(m.asset.status == "purged" for m in post.media):
                continue  # its files were deleted by media retention
            score = float(src.metrics.get(metric) or 0)
            if pid not in out or score > out[pid].score:
                out[pid] = Candidate(post, src, gen + 1, score, pct, rule.id)
    return sorted(out.values(), key=lambda c: -c.score)[:limit]


# --- rules CRUD ----------------------------------------------------------------------------------
FIELDS = (
    "name",
    "platforms",
    "metric",
    "min_percentile",
    "maturity_days",
    "cooldown_days",
    "max_recycles",
    "only_marked",
    "active",
)


def _validate(data: dict[str, Any]) -> None:
    if "metric" in data and data["metric"] not in METRICS:
        raise Problem(422, "bad_metric", f"metric must be one of {', '.join(METRICS)}")
    for p in data.get("platforms") or []:
        if p not in ("youtube", "instagram", "tiktok"):
            raise Problem(422, "bad_platform", f"Unknown platform '{p}'")
    if not 0 <= int(data.get("min_percentile", 80)) <= 100:
        raise Problem(422, "bad_percentile", "min_percentile is 0-100")
    if int(data.get("cooldown_days", 60)) < 7:
        raise Problem(
            422,
            "cooldown_too_short",
            "Cooldown must be at least 7 days",
            hint="Reposting sooner reads as duplicate content and hurts reach.",
        )


def list_rules(db: Session, ws: Workspace) -> list[EvergreenRule]:
    return list(
        db.scalars(
            select(EvergreenRule)
            .where(EvergreenRule.workspace_id == ws.id)
            .order_by(EvergreenRule.created_at)
        )
    )


def get_rule(db: Session, ws: Workspace, rule_id: uuid.UUID) -> EvergreenRule:
    r = db.get(EvergreenRule, rule_id)
    if r is None or r.workspace_id != ws.id:
        raise Problem(404, "rule_not_found", "Evergreen rule not found")
    return r


def create_rule(
    db: Session, ws: Workspace, data: dict[str, Any], actor: audit.Actor
) -> EvergreenRule:
    _validate(data)
    r = EvergreenRule(workspace_id=ws.id, **{k: v for k, v in data.items() if k in FIELDS})
    r.name = r.name or "Evergreen"
    db.add(r)
    db.flush()
    audit.record(
        db,
        actor,
        "evergreen.rule_created",
        workspace_id=ws.id,
        entity_type="evergreen_rule",
        entity_id=str(r.id),
        after={k: getattr(r, k) for k in FIELDS},
    )
    db.commit()
    return r


def update_rule(
    db: Session, ws: Workspace, r: EvergreenRule, data: dict[str, Any], actor: audit.Actor
) -> EvergreenRule:
    _validate({**{k: getattr(r, k) for k in FIELDS}, **data})
    before = {k: getattr(r, k) for k in data if k in FIELDS}
    for k, v in data.items():
        if k in FIELDS:
            setattr(r, k, v)
    audit.record(
        db,
        actor,
        "evergreen.rule_updated",
        workspace_id=ws.id,
        entity_type="evergreen_rule",
        entity_id=str(r.id),
        before=before,
        after={k: getattr(r, k) for k in before},
    )
    db.commit()
    return r


def delete_rule(db: Session, ws: Workspace, r: EvergreenRule, actor: audit.Actor) -> None:
    audit.record(
        db,
        actor,
        "evergreen.rule_deleted",
        workspace_id=ws.id,
        entity_type="evergreen_rule",
        entity_id=str(r.id),
    )
    db.delete(r)
    db.commit()


def set_fill(db: Session, ws: Workspace, on: bool, actor: audit.Actor) -> None:
    before = dict(ws.analytics_settings or {})
    ws.analytics_settings = {**before, "evergreen_fill": on}
    audit.record(
        db,
        actor,
        "workspace.analytics_settings",
        workspace_id=ws.id,
        entity_type="workspace",
        entity_id=str(ws.id),
        before=before,
        after=ws.analytics_settings,
    )
    db.commit()
