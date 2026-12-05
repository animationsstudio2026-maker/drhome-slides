"""Media assets: store an upload or a server-side file, probe it, flag duplicates.

Stage 4 adds S3 multipart uploads, URL/Drive/Dropbox imports, auto-fix and renditions.
"""

from __future__ import annotations

import contextlib
import json
import mimetypes
import shutil
import subprocess
import uuid
from pathlib import Path
from typing import Any, BinaryIO

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.errors import Problem
from app.core.logging import get_logger
from app.db.models import MediaAsset, MediaStatus
from app.services import audit
from app.storage import TooLarge, get_storage, new_key

log = get_logger(__name__)

VIDEO_EXT = {".mp4", ".mov", ".m4v", ".webm", ".mkv"}
IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp"}
AUDIO_EXT = {".mp3", ".m4a", ".aac", ".wav", ".ogg", ".flac"}


def kind_for(filename: str | None, mime: str | None) -> str:
    ext = Path(filename or "").suffix.lower()
    if (mime or "").startswith("video/") or ext in VIDEO_EXT:
        return "video"
    if (mime or "").startswith("image/") or ext in IMAGE_EXT:
        return "image"
    if (mime or "").startswith("audio/") or ext in AUDIO_EXT:
        return "audio"  # soundtrack for slideshows; never posted on its own
    raise Problem(
        415,
        "unsupported_media_type",
        "Only video (mp4, mov, webm), image (jpg, png, webp) and audio (mp3, m4a, wav) "
        "files are supported",
    )


def sniff(path: Path) -> tuple[str, str] | None:
    """(kind, mime) from the first bytes, or None. The client's claimed type is not trusted."""
    try:
        with path.open("rb") as f:
            head = f.read(16)
    except OSError:
        return None
    if head.startswith(b"\x89PNG"):
        return "image", "image/png"
    if head.startswith(b"\xff\xd8\xff"):
        return "image", "image/jpeg"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image", "image/webp"
    if head[:4] == b"RIFF" and head[8:12] == b"WAVE":
        return "audio", "audio/wav"
    if head[4:8] == b"ftyp":
        brand = head[8:12]
        if brand in (b"M4A ", b"M4B "):
            return "audio", "audio/mp4"
        return "video", "video/quicktime" if brand == b"qt  " else "video/mp4"
    if head.startswith(b"\x1aE\xdf\xa3"):
        return "video", "video/webm"
    if head.startswith((b"ID3", b"\xff\xfb", b"\xff\xf3", b"\xff\xf2")):
        return "audio", "audio/mpeg"
    if head.startswith(b"OggS"):
        return "audio", "audio/ogg"
    if head.startswith(b"fLaC"):
        return "audio", "audio/flac"
    return None


def probe(path: Path) -> dict[str, Any]:
    """ffprobe summary; {} when ffprobe is missing or the file is unreadable."""
    exe = shutil.which("ffprobe")
    if not exe:
        return {}
    try:
        out = subprocess.run(  # noqa: S603 - fixed argv, no shell
            [
                exe,
                "-v",
                "error",
                "-protocol_whitelist",
                "file",
                "-print_format",
                "json",
                "-show_format",
                "-show_streams",
                str(path),
            ],
            capture_output=True,
            timeout=60,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return {}
    if out.returncode != 0:
        return {"error": out.stderr.decode(errors="replace")[:500]}
    try:
        data: dict[str, Any] = json.loads(out.stdout)
    except ValueError:
        return {}
    return data


def _apply_probe(asset: MediaAsset, data: dict[str, Any]) -> None:
    streams = data.get("streams") or []
    v = next((s for s in streams if s.get("codec_type") == "video"), None)
    a = next((s for s in streams if s.get("codec_type") == "audio"), None)
    fmt = data.get("format") or {}
    if v:
        asset.width = _int(v.get("width"))
        asset.height = _int(v.get("height"))
        rate = str(v.get("avg_frame_rate") or v.get("r_frame_rate") or "0/1")
        num, _, den = rate.partition("/")
        try:
            asset.fps = round(float(num) / float(den or 1), 3) if float(den or 1) else None
        except ValueError:
            asset.fps = None
    dur = fmt.get("duration") or (v or {}).get("duration")
    if dur:
        with contextlib.suppress(ValueError):
            asset.duration_ms = int(float(dur) * 1000)
    asset.probe = {
        "format": fmt.get("format_name"),
        "bit_rate": _int(fmt.get("bit_rate")),
        "video_codec": (v or {}).get("codec_name"),
        "pix_fmt": (v or {}).get("pix_fmt"),
        "audio_codec": (a or {}).get("codec_name"),
        "audio_rate": _int((a or {}).get("sample_rate")),
    }
    if data.get("error"):
        asset.probe["error"] = data["error"]


def _image_size(asset: MediaAsset, path: Path) -> None:
    """Pillow fallback when ffprobe is missing; unreadable images fail here, not at publish."""
    from app.media import images

    try:
        asset.width, asset.height = images.size_of(path)
        asset.status = MediaStatus.READY
    except Exception:
        asset.status = MediaStatus.FAILED
        asset.error = "The file could not be read as an image"


def _int(v: Any) -> int | None:
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def ingest_stream(
    db: Session,
    workspace_id: uuid.UUID,
    stream: BinaryIO,
    filename: str | None,
    mime: str | None,
    actor: audit.Actor,
    *,
    source: str = "upload",
    source_ref: str | None = None,
    created_by: uuid.UUID | None = None,
) -> MediaAsset:
    kind_for(filename, mime)  # reject unsupported types before storing anything
    storage = get_storage()
    key = new_key(str(workspace_id), filename)
    max_bytes = get_settings().max_upload_mb * 1024 * 1024
    try:
        size, digest = storage.put_stream(key, stream, max_bytes)
    except TooLarge as exc:
        raise Problem(413, "file_too_large", str(exc)) from None
    if size == 0:
        storage.delete(key)
        raise Problem(400, "empty_file", "The file is empty")
    return register(
        db,
        workspace_id,
        key,
        size,
        digest,
        filename,
        mime,
        actor,
        source=source,
        source_ref=source_ref,
        created_by=created_by,
    )


def register(
    db: Session,
    workspace_id: uuid.UUID,
    key: str,
    size: int,
    digest: str,
    filename: str | None,
    mime: str | None,
    actor: audit.Actor,
    *,
    source: str = "upload",
    source_ref: str | None = None,
    created_by: uuid.UUID | None = None,
) -> MediaAsset:
    """Record an object already in storage: probe it, make a thumbnail, flag duplicates."""
    storage = get_storage()
    kind = kind_for(filename, mime)
    sniffed = sniff(storage.local_path(key))
    if sniffed:
        kind, mime = sniffed
    asset = MediaAsset(
        workspace_id=workspace_id,
        kind=kind,
        status=MediaStatus.UPLOADED,
        filename=(filename or "")[:255] or None,
        mime=mime or mimetypes.guess_type(filename or "")[0],
        storage_key=key,
        sha256=digest,
        size=size,
        source=source,
        source_ref=source_ref,
        created_by=created_by,
    )
    _apply_probe(asset, probe(storage.local_path(key)))
    if asset.probe.get("error") and kind in ("video", "audio"):
        asset.status = MediaStatus.FAILED
        asset.error = f"The file could not be read as {kind}"
    elif kind == "image" and not asset.width:
        _image_size(asset, storage.local_path(key))
    else:
        asset.status = MediaStatus.READY
    db.add(asset)
    db.flush()
    if asset.kind == "video" and asset.status == MediaStatus.READY:
        from app.services import renditions

        thumb = renditions.thumbnail(db, asset)
        if thumb is not None:
            asset.thumbnail_key = thumb.storage_key
    dup = duplicate_of(db, asset)
    audit.record(
        db,
        actor,
        "media.created",
        workspace_id=workspace_id,
        entity_type="media",
        entity_id=str(asset.id),
        after={"kind": kind, "size": size, "filename": asset.filename, "duplicate_of": dup},
    )
    db.commit()
    return asset


def ingest_path(
    db: Session, workspace_id: uuid.UUID, path: str, actor: audit.Actor, **kw: Any
) -> MediaAsset:
    """Import a file already on the server. Only allowed under IMPORT_ROOTS."""
    p = Path(path).expanduser().resolve()
    roots = [Path(r).expanduser().resolve() for r in get_settings().import_roots]
    if not roots:
        raise Problem(
            403,
            "path_import_disabled",
            "Importing server files by path is off",
            hint="Set IMPORT_ROOTS in .env to the folders PostPilot may read, or upload the file.",
        )
    if not any(p == r or r in p.parents for r in roots):
        raise Problem(403, "path_not_allowed", "That path is outside IMPORT_ROOTS")
    if not p.is_file():
        raise Problem(404, "file_not_found", f"No file at {path}")
    with p.open("rb") as f:
        return ingest_stream(
            db,
            workspace_id,
            f,
            p.name,
            mimetypes.guess_type(p.name)[0],
            actor,
            source="local",
            source_ref=str(p),
            **kw,
        )


def duplicate_of(db: Session, asset: MediaAsset) -> str | None:
    if not asset.sha256:
        return None
    other = db.scalar(
        select(MediaAsset.id)
        .where(
            MediaAsset.workspace_id == asset.workspace_id,
            MediaAsset.sha256 == asset.sha256,
            MediaAsset.id != asset.id,
        )
        .limit(1)
    )
    return str(other) if other else None


def get_asset(db: Session, ws_id: uuid.UUID, asset_id: uuid.UUID | str) -> MediaAsset:
    try:
        aid = asset_id if isinstance(asset_id, uuid.UUID) else uuid.UUID(str(asset_id))
    except ValueError:
        raise Problem(404, "not_found", "Media not found") from None
    asset = db.get(MediaAsset, aid)
    if not asset or asset.workspace_id != ws_id:
        raise Problem(404, "not_found", "Media not found")
    return asset
