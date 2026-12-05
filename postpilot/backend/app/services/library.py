"""Caption templates and hashtag groups (workspace library)."""

from __future__ import annotations

import re
import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.errors import Problem
from app.db.models import CaptionTemplate, HashtagGroup, Workspace
from app.services import audit

_TAG = re.compile(r"[^\w]", re.UNICODE)


def clean_tags(tags: list[str]) -> list[str]:
    out: list[str] = []
    for t in tags:
        t = _TAG.sub("", t.lstrip("#").strip())
        if t and t.lower() not in {x.lower() for x in out}:
            out.append(t)
    return out[:60]


def list_items[M: (CaptionTemplate, HashtagGroup)](
    db: Session, ws: Workspace, model: type[M]
) -> list[M]:
    return list(db.scalars(select(model).where(model.workspace_id == ws.id).order_by(model.name)))


def get_item[M: (CaptionTemplate, HashtagGroup)](
    db: Session, ws: Workspace, model: type[M], item_id: uuid.UUID
) -> M:
    row = db.get(model, item_id)
    if row is None or row.workspace_id != ws.id:
        raise Problem(404, "not_found", f"{model.__name__} not found")
    return row


def _norm(model: type[Any], data: dict[str, Any]) -> dict[str, Any]:
    if model is HashtagGroup and "tags" in data:
        data["tags"] = clean_tags(data["tags"])
    if model is CaptionTemplate and data.get("platform") not in (
        None,
        "youtube",
        "instagram",
        "tiktok",
    ):
        raise Problem(422, "bad_platform", "platform must be youtube, instagram, tiktok or empty")
    return data


def save[M: (CaptionTemplate, HashtagGroup)](
    db: Session,
    ws: Workspace,
    model: type[M],
    data: dict[str, Any],
    actor: audit.Actor,
    row: M | None = None,
) -> M:
    data = _norm(model, dict(data))
    created = row is None
    if row is None:
        row = model(workspace_id=ws.id, **data)
        db.add(row)
    else:
        for k, v in data.items():
            setattr(row, k, v)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise Problem(
            409,
            "name_taken",
            f"A {model.__tablename__[:-1].replace('_', ' ')} with that name exists",
        ) from None
    audit.record(
        db,
        actor,
        f"{model.__tablename__}.{'created' if created else 'updated'}",
        workspace_id=ws.id,
        entity_type=model.__tablename__,
        entity_id=str(row.id),
        after={k: v for k, v in data.items() if k != "workspace_id"},
    )
    db.commit()
    return row


def delete(
    db: Session, ws: Workspace, row: CaptionTemplate | HashtagGroup, actor: audit.Actor
) -> None:
    audit.record(
        db,
        actor,
        f"{row.__tablename__}.deleted",
        workspace_id=ws.id,
        entity_type=row.__tablename__,
        entity_id=str(row.id),
    )
    db.delete(row)
    db.commit()


def apply_template(t: CaptionTemplate, title: str | None, hashtags: list[str]) -> str:
    """Fill {title} and {hashtags} placeholders."""
    return (
        t.body.replace("{title}", title or "")
        .replace("{hashtags}", " ".join(f"#{h}" for h in hashtags))
        .strip()
    )
