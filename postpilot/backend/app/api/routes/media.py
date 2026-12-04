from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, File, Query, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.content_schemas import ImportPathIn, MediaOut
from app.api.deps import WorkspaceContext, require
from app.core.errors import Problem
from app.db.models import MediaAsset
from app.db.session import get_db
from app.permissions import Perm
from app.services import media as svc
from app.storage import get_storage, verify_signature

router = APIRouter(prefix="/media", tags=["media"])


@router.post("", response_model=MediaOut, status_code=201)
def upload(
    file: UploadFile = File(...),
    ctx: WorkspaceContext = Depends(require(Perm.CONTENT_WRITE)),
    db: Session = Depends(get_db),
) -> MediaOut:
    asset = svc.ingest_stream(
        db,
        ctx.workspace.id,
        file.file,
        file.filename,
        file.content_type,
        ctx.actor,
        created_by=ctx.user.id,
    )
    return MediaOut.of(asset, svc.duplicate_of(db, asset))


@router.post("/import-path", response_model=MediaOut, status_code=201)
def import_path(
    body: ImportPathIn,
    ctx: WorkspaceContext = Depends(require(Perm.CONTENT_WRITE)),
    db: Session = Depends(get_db),
) -> MediaOut:
    asset = svc.ingest_path(db, ctx.workspace.id, body.path, ctx.actor, created_by=ctx.user.id)
    return MediaOut.of(asset, svc.duplicate_of(db, asset))


@router.get("", response_model=list[MediaOut])
def list_media(
    limit: int = Query(default=50, ge=1, le=200),
    ctx: WorkspaceContext = Depends(require(Perm.CONTENT_READ)),
    db: Session = Depends(get_db),
) -> list[MediaOut]:
    rows = db.scalars(
        select(MediaAsset)
        .where(MediaAsset.workspace_id == ctx.workspace.id)
        .order_by(MediaAsset.id.desc())
        .limit(limit)
    )
    return [MediaOut.of(a) for a in rows]


@router.get("/{media_id}", response_model=MediaOut)
def get_media(
    media_id: uuid.UUID,
    ctx: WorkspaceContext = Depends(require(Perm.CONTENT_READ)),
    db: Session = Depends(get_db),
) -> MediaOut:
    a = svc.get_asset(db, ctx.workspace.id, media_id)
    return MediaOut.of(a, svc.duplicate_of(db, a))


@router.get("/{media_id}/file", include_in_schema=False)
def media_file(
    media_id: uuid.UUID, exp: int, sig: str, db: Session = Depends(get_db)
) -> FileResponse:
    """Signed, time-limited file access (for previews; no session needed)."""
    a = db.get(MediaAsset, media_id)
    if not a or not verify_signature(a.storage_key, exp, sig):
        raise Problem(404, "not_found", "File not found or link expired")
    path = get_storage().local_path(a.storage_key)
    if not path.exists():
        raise Problem(404, "not_found", "File not found")
    return FileResponse(path, media_type=a.mime or "application/octet-stream")
