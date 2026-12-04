from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.content_schemas import (
    AttemptOut,
    PostIn,
    PostOut,
    PostPatch,
    PublicationAction,
    PublicationOut,
    PublishNowIn,
)
from app.api.deps import WorkspaceContext, require
from app.db.models import Publication, PublishAttempt
from app.db.session import get_db
from app.permissions import Perm
from app.services import posts as svc
from app.services import publisher

router = APIRouter(tags=["posts"])


def _pubs(db: Session, post_id: uuid.UUID) -> list[Publication]:
    return list(
        db.scalars(
            select(Publication).where(Publication.post_id == post_id).order_by(Publication.platform)
        )
    )


@router.post("/posts", response_model=PostOut, status_code=201)
def create_post(
    body: PostIn,
    ctx: WorkspaceContext = Depends(require(Perm.CONTENT_WRITE)),
    db: Session = Depends(get_db),
) -> PostOut:
    post, warnings = svc.create_post(
        db,
        ctx.workspace,
        ctx.actor,
        media_ids=list(body.media_ids),
        variants={k: svc.VariantIn(**v.model_dump()) for k, v in body.variants.items()},
        title_internal=body.title_internal,
        tags=body.tags,
        source="api" if ctx.auth.token else "ui",
        created_by=ctx.user.id,
    )
    post = svc.get_post(db, ctx.workspace.id, post.id)
    return PostOut.of(post, [], warnings)


@router.get("/posts", response_model=list[PostOut])
def list_posts(
    status: str | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    before: uuid.UUID | None = None,
    ctx: WorkspaceContext = Depends(require(Perm.CONTENT_READ)),
    db: Session = Depends(get_db),
) -> list[PostOut]:
    rows = svc.list_posts(db, ctx.workspace.id, status=status, limit=limit, before=before)
    return [PostOut.of(p, _pubs(db, p.id)) for p in rows]


@router.get("/posts/{post_id}", response_model=PostOut)
def get_post(
    post_id: uuid.UUID,
    ctx: WorkspaceContext = Depends(require(Perm.CONTENT_READ)),
    db: Session = Depends(get_db),
) -> PostOut:
    p = svc.get_post(db, ctx.workspace.id, post_id)
    return PostOut.of(p, _pubs(db, p.id))


@router.patch("/posts/{post_id}", response_model=PostOut)
def update_post(
    post_id: uuid.UUID,
    body: PostPatch,
    ctx: WorkspaceContext = Depends(require(Perm.CONTENT_WRITE)),
    db: Session = Depends(get_db),
) -> PostOut:
    p = svc.get_post(db, ctx.workspace.id, post_id)
    warnings: list[str] = []
    if body.variants is not None:
        warnings = svc.set_variants(
            db, p, {k: svc.VariantIn(**v.model_dump()) for k, v in body.variants.items()}, ctx.actor
        )
    if body.title_internal is not None:
        p.title_internal = body.title_internal
    if body.tags is not None:
        p.tags = body.tags
    db.commit()
    p = svc.get_post(db, ctx.workspace.id, post_id)
    return PostOut.of(p, _pubs(db, p.id), warnings)


@router.delete("/posts/{post_id}", status_code=204)
def delete_post(
    post_id: uuid.UUID,
    ctx: WorkspaceContext = Depends(require(Perm.CONTENT_WRITE)),
    db: Session = Depends(get_db),
) -> Response:
    svc.delete_post(db, svc.get_post(db, ctx.workspace.id, post_id), ctx.actor)
    return Response(status_code=204)


@router.post("/posts/{post_id}/approve", response_model=PostOut)
def approve(
    post_id: uuid.UUID,
    ctx: WorkspaceContext = Depends(require(Perm.APPROVE)),
    db: Session = Depends(get_db),
) -> PostOut:
    p = svc.approve(db, svc.get_post(db, ctx.workspace.id, post_id), ctx.actor, ctx.user.id)
    return PostOut.of(p, _pubs(db, p.id))


@router.post("/posts/{post_id}/publish-now", response_model=PostOut)
def publish_now(
    post_id: uuid.UUID,
    body: PublishNowIn,
    ctx: WorkspaceContext = Depends(require(Perm.PUBLISH_NOW)),
    db: Session = Depends(get_db),
) -> PostOut:
    """Publish immediately. Safe to repeat: an existing publication is reused, never duplicated."""
    p = svc.get_post(db, ctx.workspace.id, post_id)
    publisher.post_now(db, ctx.workspace, p, list(body.account_ids), ctx.actor)
    db.expire_all()
    p = svc.get_post(db, ctx.workspace.id, post_id)
    return PostOut.of(p, _pubs(db, p.id))


@router.get("/publications", response_model=list[PublicationOut])
def list_publications(
    post_id: uuid.UUID | None = None,
    state: str | None = None,
    limit: int = Query(default=100, ge=1, le=500),
    ctx: WorkspaceContext = Depends(require(Perm.CONTENT_READ)),
    db: Session = Depends(get_db),
) -> list[Publication]:
    q = select(Publication).where(Publication.workspace_id == ctx.workspace.id)
    if post_id:
        q = q.where(Publication.post_id == post_id)
    if state:
        q = q.where(Publication.state == state)
    return list(db.scalars(q.order_by(Publication.scheduled_at.desc()).limit(limit)))


@router.get("/publications/{pub_id}/attempts", response_model=list[AttemptOut])
def attempts(
    pub_id: uuid.UUID,
    ctx: WorkspaceContext = Depends(require(Perm.CONTENT_READ)),
    db: Session = Depends(get_db),
) -> list[PublishAttempt]:
    pub = publisher.get_publication(db, ctx.workspace.id, pub_id)
    return list(
        db.scalars(
            select(PublishAttempt)
            .where(PublishAttempt.publication_id == pub.id)
            .order_by(PublishAttempt.attempt_no)
        )
    )


@router.post("/publications/{pub_id}/action", response_model=PublicationOut)
def publication_action(
    pub_id: uuid.UUID,
    body: PublicationAction,
    ctx: WorkspaceContext = Depends(require(Perm.SCHEDULE_WRITE)),
    db: Session = Depends(get_db),
) -> Publication:
    pub = publisher.get_publication(db, ctx.workspace.id, pub_id)
    pub = publisher.change_publication(db, pub, body.action, ctx.actor)
    db.refresh(pub)
    return pub
