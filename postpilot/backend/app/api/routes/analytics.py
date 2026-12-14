"""Analytics (overview, top posts, best times, platforms, CSV) and evergreen rules."""

from __future__ import annotations

import uuid
from typing import Any, Literal

from fastapi import APIRouter, Depends, Query, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.deps import WorkspaceContext, require
from app.db.models import EvergreenRule
from app.db.session import get_db
from app.permissions import Perm
from app.services import analytics, evergreen

router = APIRouter(tags=["analytics"])

PlatformQ = Literal["youtube", "instagram", "tiktok"]


@router.get("/analytics/overview")
def overview(
    days: int = Query(28, ge=1, le=366),
    platform: PlatformQ | None = None,
    ctx: WorkspaceContext = Depends(require(Perm.ANALYTICS_READ)),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return analytics.overview(db, ctx.workspace, days, platform=platform)


@router.get("/analytics/posts")
def top_posts(
    days: int = Query(28, ge=1, le=366),
    sort: str = "views",
    limit: int = Query(20, ge=1, le=200),
    platform: PlatformQ | None = None,
    ctx: WorkspaceContext = Depends(require(Perm.ANALYTICS_READ)),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return analytics.top_posts(db, ctx.workspace, days, sort=sort, limit=limit, platform=platform)


@router.get("/analytics/best-times")
def best_times(
    platform: PlatformQ | None = None,
    account_id: uuid.UUID | None = None,
    metric: Literal["views", "engagement", "likes"] = "views",
    ctx: WorkspaceContext = Depends(require(Perm.ANALYTICS_READ)),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return analytics.best_times(
        db, ctx.workspace, platform=platform, account_id=account_id, metric=metric
    )


@router.get("/analytics/platforms")
def platforms(
    days: int = Query(28, ge=1, le=366),
    ctx: WorkspaceContext = Depends(require(Perm.ANALYTICS_READ)),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return analytics.platforms(db, ctx.workspace, days)


@router.get("/analytics/export.csv")
def export_csv(
    days: int = Query(90, ge=1, le=3660),
    ctx: WorkspaceContext = Depends(require(Perm.ANALYTICS_READ)),
    db: Session = Depends(get_db),
) -> Response:
    return Response(
        analytics.export_csv(db, ctx.workspace, days),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="postpilot-analytics.csv"'},
    )


# --- evergreen -----------------------------------------------------------------------------------
class RuleIn(BaseModel):
    name: str = Field("Evergreen", max_length=120)
    platforms: list[PlatformQ] = Field(default_factory=list)
    metric: Literal["views", "engagement", "likes", "shares", "saves"] = "views"
    min_percentile: int = Field(80, ge=0, le=100)
    maturity_days: int = Field(14, ge=1, le=365)
    cooldown_days: int = Field(60, ge=7, le=3650)
    max_recycles: int | None = Field(3, ge=1, le=100)
    only_marked: bool = False
    active: bool = True


class RulePatch(BaseModel):
    name: str | None = Field(None, max_length=120)
    platforms: list[PlatformQ] | None = None
    metric: Literal["views", "engagement", "likes", "shares", "saves"] | None = None
    min_percentile: int | None = Field(None, ge=0, le=100)
    maturity_days: int | None = Field(None, ge=1, le=365)
    cooldown_days: int | None = Field(None, ge=7, le=3650)
    max_recycles: int | None = Field(None, ge=1, le=100)
    only_marked: bool | None = None
    active: bool | None = None


class RuleOut(BaseModel):
    model_config = {"from_attributes": True}

    id: uuid.UUID
    name: str
    platforms: list[str]
    metric: str
    min_percentile: int
    maturity_days: int
    cooldown_days: int
    max_recycles: int | None
    only_marked: bool
    active: bool


class EvergreenOut(BaseModel):
    fill: bool
    rules: list[RuleOut]


class FillIn(BaseModel):
    fill: bool


def _out(db: Session, ctx: WorkspaceContext) -> EvergreenOut:
    return EvergreenOut(
        fill=evergreen.enabled(ctx.workspace),
        rules=[RuleOut.model_validate(r) for r in evergreen.list_rules(db, ctx.workspace)],
    )


@router.get("/evergreen", response_model=EvergreenOut)
def get_evergreen(
    ctx: WorkspaceContext = Depends(require(Perm.CONTENT_READ)), db: Session = Depends(get_db)
) -> EvergreenOut:
    return _out(db, ctx)


@router.put("/evergreen", response_model=EvergreenOut)
def set_fill(
    body: FillIn,
    ctx: WorkspaceContext = Depends(require(Perm.SCHEDULE_WRITE)),
    db: Session = Depends(get_db),
) -> EvergreenOut:
    evergreen.set_fill(db, ctx.workspace, body.fill, ctx.actor)
    return _out(db, ctx)


@router.post("/evergreen-rules", response_model=RuleOut, status_code=201)
def create_rule(
    body: RuleIn,
    ctx: WorkspaceContext = Depends(require(Perm.SCHEDULE_WRITE)),
    db: Session = Depends(get_db),
) -> EvergreenRule:
    return evergreen.create_rule(db, ctx.workspace, body.model_dump(), ctx.actor)


@router.patch("/evergreen-rules/{rule_id}", response_model=RuleOut)
def update_rule(
    rule_id: uuid.UUID,
    body: RulePatch,
    ctx: WorkspaceContext = Depends(require(Perm.SCHEDULE_WRITE)),
    db: Session = Depends(get_db),
) -> EvergreenRule:
    r = evergreen.get_rule(db, ctx.workspace, rule_id)
    data = body.model_dump(exclude_unset=True)
    if data.get("max_recycles", 0) is None and "max_recycles" in body.model_fields_set:
        data["max_recycles"] = None  # explicit null = unlimited
    return evergreen.update_rule(db, ctx.workspace, r, data, ctx.actor)


@router.delete("/evergreen-rules/{rule_id}", status_code=204)
def delete_rule(
    rule_id: uuid.UUID,
    ctx: WorkspaceContext = Depends(require(Perm.SCHEDULE_WRITE)),
    db: Session = Depends(get_db),
) -> Response:
    evergreen.delete_rule(
        db, ctx.workspace, evergreen.get_rule(db, ctx.workspace, rule_id), ctx.actor
    )
    return Response(status_code=204)


@router.get("/evergreen/candidates")
def candidates(
    account_id: uuid.UUID,
    ctx: WorkspaceContext = Depends(require(Perm.CONTENT_READ)),
    db: Session = Depends(get_db),
) -> list[dict[str, Any]]:
    from app.services.accounts import get_account

    acct = get_account(db, ctx.workspace.id, account_id)
    return [
        {
            "post_id": str(c.post.id),
            "title": c.post.title_internal,
            "generation": c.generation,
            "score": c.score,
            "percentile": c.percentile,
            "source_url": c.source.remote_url,
        }
        for c in evergreen.candidates(db, ctx.workspace, acct)
    ]
