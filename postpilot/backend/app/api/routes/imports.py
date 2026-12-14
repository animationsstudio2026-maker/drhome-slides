"""Getting media in: browser multipart uploads to S3, URL and bundle imports, watch folders,
plus signed file access and per-platform media checks."""

from __future__ import annotations

import math
import mimetypes
import uuid
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.content_schemas import MediaOut, PostOut
from app.api.deps import WorkspaceContext, require
from app.api.routes.posts import _pubs
from app.core.config import get_settings
from app.core.errors import Problem
from app.db.models import WatchFolder
from app.db.session import get_db
from app.permissions import Perm
from app.services import audit, imports, media, posts, renditions, scheduling
from app.storage import S3Storage, get_storage, hash_file, new_key, verify_signature

router = APIRouter(tags=["imports"])

PART_MB = 16  # 16 MB parts: up to ~160 GB in S3's 10,000 parts


# --- signed file access (local storage; S3 serves its own presigned URLs) -----------------------
@router.get("/files/{key:path}", include_in_schema=False)
def signed_file(key: str, exp: int, sig: str) -> FileResponse:
    if not verify_signature(key, exp, sig):
        raise Problem(404, "not_found", "File not found or link expired")
    st = get_storage()
    try:
        path = st.local_path(key)
    except ValueError:
        raise Problem(404, "not_found", "File not found") from None
    if not path.exists():
        raise Problem(404, "not_found", "File not found")
    return FileResponse(path, media_type=mimetypes.guess_type(key)[0] or "application/octet-stream")


# --- browser multipart uploads -----------------------------------------------------------------
class MultipartIn(BaseModel):
    filename: str = Field(min_length=1, max_length=255)
    mime: str | None = None
    size: int = Field(gt=0)


class MultipartOut(BaseModel):
    key: str
    upload_id: str
    part_size: int
    parts: int


class SignPartsIn(BaseModel):
    key: str
    upload_id: str
    part_numbers: list[int] = Field(min_length=1, max_length=1000)


class PartIn(BaseModel):
    part: int = Field(ge=1, le=10000)
    etag: str


class CompleteIn(BaseModel):
    key: str
    upload_id: str
    parts: list[PartIn] = Field(min_length=1)
    filename: str = Field(min_length=1, max_length=255)
    mime: str | None = None


class AbortIn(BaseModel):
    key: str
    upload_id: str


def _s3() -> S3Storage:
    st = get_storage()
    if not isinstance(st, S3Storage):
        raise Problem(
            409,
            "multipart_needs_s3",
            "Multipart uploads need S3/R2/MinIO storage",
            hint="Use POST /media (simple upload), or set the S3_* keys in .env.",
        )
    return st


def _own_key(ctx: WorkspaceContext, key: str) -> str:
    if not key.startswith(f"ws/{ctx.workspace.id}/") or ".." in key:
        raise Problem(403, "forbidden", "That upload belongs to another workspace")
    return key


@router.get("/uploads/config")
def upload_config(ctx: WorkspaceContext = Depends(require(Perm.CONTENT_WRITE))) -> dict[str, Any]:
    st = get_storage()
    return {
        "multipart": isinstance(st, S3Storage),
        "part_size": PART_MB * 1024 * 1024,
        "max_mb": get_settings().max_upload_mb,
    }


@router.post("/uploads/multipart", response_model=MultipartOut, status_code=201)
def start_multipart(
    body: MultipartIn, ctx: WorkspaceContext = Depends(require(Perm.CONTENT_WRITE))
) -> MultipartOut:
    st = _s3()
    media.kind_for(body.filename, body.mime)
    max_bytes = get_settings().max_upload_mb * 1024 * 1024
    if body.size > max_bytes:
        raise Problem(413, "file_too_large", f"Larger than {get_settings().max_upload_mb} MB")
    part = PART_MB * 1024 * 1024
    key = new_key(str(ctx.workspace.id), body.filename)
    upload_id = st.create_multipart(key, body.mime)
    n = math.ceil(body.size / part)
    return MultipartOut(key=key, upload_id=upload_id, part_size=part, parts=n)


@router.post("/uploads/multipart/sign")
def sign_parts(
    body: SignPartsIn, ctx: WorkspaceContext = Depends(require(Perm.CONTENT_WRITE))
) -> dict[str, dict[int, str]]:
    st = _s3()
    key = _own_key(ctx, body.key)
    return {"urls": {n: st.sign_part(key, body.upload_id, n) for n in body.part_numbers}}


@router.get("/uploads/multipart/parts")
def list_parts(
    key: str,
    upload_id: str,
    ctx: WorkspaceContext = Depends(require(Perm.CONTENT_WRITE)),
) -> dict[str, list[dict[str, Any]]]:
    """Parts already uploaded: a resumed upload skips them."""
    st = _s3()
    return {"parts": st.list_parts(_own_key(ctx, key), upload_id)}


@router.post("/uploads/multipart/complete", response_model=MediaOut, status_code=201)
def complete_multipart(
    body: CompleteIn,
    ctx: WorkspaceContext = Depends(require(Perm.CONTENT_WRITE)),
    db: Session = Depends(get_db),
) -> MediaOut:
    st = _s3()
    key = _own_key(ctx, body.key)
    st.complete_multipart(key, body.upload_id, [p.model_dump() for p in body.parts])
    size = st.size_of(key)
    if size > get_settings().max_upload_mb * 1024 * 1024:
        st.delete(key)
        raise Problem(413, "file_too_large", f"Larger than {get_settings().max_upload_mb} MB")
    digest = hash_file(st.local_path(key))
    asset = media.register(
        db,
        ctx.workspace.id,
        key,
        size,
        digest,
        body.filename,
        body.mime,
        ctx.actor,
        created_by=ctx.user.id,
    )
    return MediaOut.of(asset, media.duplicate_of(db, asset))


@router.post("/uploads/multipart/abort", status_code=204)
def abort_multipart(
    body: AbortIn, ctx: WorkspaceContext = Depends(require(Perm.CONTENT_WRITE))
) -> Response:
    _s3().abort_multipart(_own_key(ctx, body.key), body.upload_id)
    return Response(status_code=204)


# --- imports -------------------------------------------------------------------------------------
class UrlIn(BaseModel):
    url: str = Field(min_length=8, max_length=4096)


class BundleIn(BaseModel):
    path: str
    schedule: bool = False  # add the new post to the default queue


@router.post("/media/import-url", response_model=MediaOut, status_code=201)
def import_url(
    body: UrlIn,
    ctx: WorkspaceContext = Depends(require(Perm.CONTENT_WRITE)),
    db: Session = Depends(get_db),
) -> MediaOut:
    """A public URL, or a Google Drive / Dropbox share link."""
    asset = imports.import_url(db, ctx.workspace, body.url, ctx.actor, created_by=ctx.user.id)
    return MediaOut.of(asset, media.duplicate_of(db, asset))


@router.post("/posts/import-bundle", response_model=PostOut, status_code=201)
def import_bundle(
    body: BundleIn,
    ctx: WorkspaceContext = Depends(require(Perm.CONTENT_WRITE)),
    db: Session = Depends(get_db),
) -> PostOut:
    """A server folder (under IMPORT_ROOTS) with one video or images + caption.txt/meta.json."""
    folder = imports.check_root(body.path)
    post, _ = imports.import_bundle(
        db, ctx.workspace, folder, ctx.actor, source="bundle", created_by=ctx.user.id
    )
    if body.schedule:
        q = scheduling.get_queue(db, ctx.workspace, None)
        plan = scheduling.plan_queue(db, ctx.workspace, [post], q)
        scheduling.commit(db, ctx.workspace, plan, ctx.actor, batch_id=scheduling.new_batch_id())
        db.commit()
    db.expire_all()
    post = posts.get_post(db, ctx.workspace.id, post.id)
    return PostOut.of(post, _pubs(db, post.id))


@router.get("/posts/{post_id}/media-check")
def media_check(
    post_id: uuid.UUID,
    ctx: WorkspaceContext = Depends(require(Perm.CONTENT_READ)),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Per platform: what's wrong with the media, and whether PostPilot fixes it automatically."""
    post = posts.get_post(db, ctx.workspace.id, post_id)
    out = {}
    for p in ("youtube", "instagram", "tiktok"):
        issues = renditions.check(post, p)
        out[p] = {
            "ok": not any(not i.fixable for i in issues),
            "as": "slideshow video" if post.kind == "carousel" and p == "youtube" else post.kind,
            "issues": [i.as_dict() for i in issues],
        }
    return {"post_id": str(post.id), "kind": post.kind, "platforms": out}


# --- watch folders -------------------------------------------------------------------------------
class WatchIn(BaseModel):
    path: str
    auto_schedule: bool = True
    queue_id: uuid.UUID | None = None
    account_ids: list[uuid.UUID] = Field(default_factory=list)
    enabled: bool = True


class WatchPatch(BaseModel):
    auto_schedule: bool | None = None
    queue_id: uuid.UUID | None = None
    account_ids: list[uuid.UUID] | None = None
    enabled: bool | None = None


class WatchOut(BaseModel):
    id: uuid.UUID
    path: str
    enabled: bool
    auto_schedule: bool
    queue_id: uuid.UUID | None
    account_ids: list[str]
    last_scan_at: datetime | None
    last_error: str | None

    model_config = {"from_attributes": True}


def _watch(db: Session, ctx: WorkspaceContext, wid: uuid.UUID) -> WatchFolder:
    wf = db.get(WatchFolder, wid)
    if not wf or wf.workspace_id != ctx.workspace.id:
        raise Problem(404, "not_found", "Watch folder not found")
    return wf


@router.get("/watch-folders", response_model=list[WatchOut])
def list_watch(
    ctx: WorkspaceContext = Depends(require(Perm.CONTENT_READ)), db: Session = Depends(get_db)
) -> list[WatchFolder]:
    return list(db.scalars(select(WatchFolder).where(WatchFolder.workspace_id == ctx.workspace.id)))


@router.post("/watch-folders", response_model=WatchOut, status_code=201)
def create_watch(
    body: WatchIn,
    ctx: WorkspaceContext = Depends(require(Perm.SETTINGS_MANAGE)),
    db: Session = Depends(get_db),
) -> WatchFolder:
    path = str(imports.check_root(body.path))
    if body.queue_id:
        scheduling.get_queue(db, ctx.workspace, body.queue_id)
    exists = db.scalar(
        select(WatchFolder).where(
            WatchFolder.workspace_id == ctx.workspace.id, WatchFolder.path == path
        )
    )
    if exists:
        raise Problem(409, "already_watched", "That folder is already watched")
    wf = WatchFolder(
        workspace_id=ctx.workspace.id,
        path=path,
        enabled=body.enabled,
        auto_schedule=body.auto_schedule,
        queue_id=body.queue_id,
        account_ids=[str(a) for a in body.account_ids],
        created_by=ctx.user.id,
    )
    db.add(wf)
    db.flush()
    audit.record(
        db,
        ctx.actor,
        "watch.create",
        workspace_id=ctx.workspace.id,
        entity_type="watch_folder",
        entity_id=str(wf.id),
        after={"path": path, "auto_schedule": wf.auto_schedule},
    )
    db.commit()
    return wf


@router.patch("/watch-folders/{wid}", response_model=WatchOut)
def patch_watch(
    wid: uuid.UUID,
    body: WatchPatch,
    ctx: WorkspaceContext = Depends(require(Perm.SETTINGS_MANAGE)),
    db: Session = Depends(get_db),
) -> WatchFolder:
    wf = _watch(db, ctx, wid)
    data = body.model_dump(exclude_unset=True)
    if "account_ids" in data:
        data["account_ids"] = [str(a) for a in data["account_ids"] or []]
    for k, v in data.items():
        setattr(wf, k, v)
    audit.record(
        db,
        ctx.actor,
        "watch.update",
        workspace_id=ctx.workspace.id,
        entity_type="watch_folder",
        entity_id=str(wf.id),
        after={k: str(v) for k, v in data.items()},
    )
    db.commit()
    return wf


@router.delete("/watch-folders/{wid}", status_code=204)
def delete_watch(
    wid: uuid.UUID,
    ctx: WorkspaceContext = Depends(require(Perm.SETTINGS_MANAGE)),
    db: Session = Depends(get_db),
) -> Response:
    wf = _watch(db, ctx, wid)
    audit.record(
        db,
        ctx.actor,
        "watch.delete",
        workspace_id=ctx.workspace.id,
        entity_type="watch_folder",
        entity_id=str(wf.id),
        before={"path": wf.path},
    )
    db.delete(wf)
    db.commit()
    return Response(status_code=204)


@router.post("/watch-folders/{wid}/scan")
def scan_watch(
    wid: uuid.UUID,
    ctx: WorkspaceContext = Depends(require(Perm.CONTENT_WRITE)),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Scan now instead of waiting for the next minute."""
    return imports.scan(db, _watch(db, ctx, wid))
