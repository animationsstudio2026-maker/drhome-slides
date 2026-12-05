"""Per-platform renditions: made once from the originals, cached by a hash of every input.

- Video posts get one rendition that meets all three platforms' rules (1080x1920 H.264 High,
  CFR, AAC 48 kHz, -14 LUFS, +faststart), optionally with the workspace watermark.
- Carousels get per-platform image renditions (Instagram 4:5, TikTok 9:16) and, for YouTube,
  a slideshow Short built from the slides.
- Anything a rendition can't fix (too long, too many slides) is reported, never cut silently.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import media as rules
from app.core.config import get_settings
from app.core.logging import get_logger
from app.db.models import MediaAsset, MediaRendition, Post, Workspace
from app.media import Issue, MediaInfo, ffmpeg, images
from app.storage import get_storage

log = get_logger(__name__)

VERSION = 1  # bump to invalidate every cached rendition after a recipe change


class RenditionError(Exception):
    def __init__(self, message: str, code: str = "media_render_failed") -> None:
        super().__init__(message)
        self.code = code


@dataclass
class Prepared:
    """What a platform adapter gets: local path, public URL maker and metadata per media item."""

    kind: str
    key: str
    path: Path
    mime: str
    size: int | None
    width: int | None
    height: int | None
    duration_ms: int | None


def _hash(params: dict[str, Any]) -> str:
    raw = json.dumps({**params, "v": VERSION}, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode()).hexdigest()


def _workdir() -> Path:
    d = Path(get_settings().media_root) / "work" / uuid.uuid4().hex
    d.mkdir(parents=True, exist_ok=True)
    return d


def _original(a: MediaAsset) -> Prepared:
    st = get_storage()
    return Prepared(
        kind=a.kind,
        key=a.storage_key,
        path=st.local_path(a.storage_key),
        mime=a.mime or ("video/mp4" if a.kind == "video" else "image/jpeg"),
        size=a.size,
        width=a.width,
        height=a.height,
        duration_ms=a.duration_ms,
    )


def _from_rendition(r: MediaRendition, kind: str) -> Prepared:
    assert r.storage_key
    return Prepared(
        kind=kind,
        key=r.storage_key,
        path=get_storage().local_path(r.storage_key),
        mime=r.mime or "application/octet-stream",
        size=r.size,
        width=r.width,
        height=r.height,
        duration_ms=r.duration_ms,
    )


def ensure(
    db: Session,
    asset: MediaAsset,
    profile: str,
    params: dict[str, Any],
    make: Callable[[Path], dict[str, Any]],
    *,
    ext: str,
    mime: str,
) -> MediaRendition:
    """Return the cached rendition for (asset, profile, params), making it if needed.

    `make(out_path)` writes the file and returns {width, height, duration_ms}.
    """
    h = _hash(params)
    st = get_storage()
    row = db.scalar(
        select(MediaRendition).where(
            MediaRendition.asset_id == asset.id,
            MediaRendition.profile == profile,
            MediaRendition.params_hash == h,
        )
    )
    if row and row.status == "ready" and row.storage_key and st.exists(row.storage_key):
        return row
    work = _workdir()
    out = work / f"out{ext}"
    try:
        try:
            info = make(out)
        except (ffmpeg.FFmpegError, images.ImageError, OSError) as exc:
            msg = str(exc)[-900:]
            log.warning("rendition_failed", asset=str(asset.id), profile=profile, error=msg)
            _save(db, row, asset, profile, h, params, status="failed", error=msg)
            raise RenditionError(f"Couldn't prepare the media ({profile}): {msg}") from None
        key = f"ws/{asset.workspace_id}/r/{asset.id.hex}/{profile}-{h[:16]}{ext}"
        size = st.put_file(key, out, mime)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return _save(
        db,
        row,
        asset,
        profile,
        h,
        params,
        status="ready",
        storage_key=key,
        mime=mime,
        size=size,
        **info,
    )


def _save(
    db: Session,
    row: MediaRendition | None,
    asset: MediaAsset,
    profile: str,
    h: str,
    params: dict[str, Any],
    **fields: Any,
) -> MediaRendition:
    if row is None:
        row = MediaRendition(
            workspace_id=asset.workspace_id,
            asset_id=asset.id,
            profile=profile,
            params_hash=h,
            params=params,
        )
        try:
            with db.begin_nested():
                db.add(row)
                db.flush()
        except IntegrityError:  # another worker made it at the same moment: use theirs
            found = db.scalar(
                select(MediaRendition).where(
                    MediaRendition.asset_id == asset.id,
                    MediaRendition.profile == profile,
                    MediaRendition.params_hash == h,
                )
            )
            assert found is not None
            row = found
    for k, v in fields.items():
        setattr(row, k, v)
    row.error = fields.get("error")
    db.flush()
    return row


# --- recipes ---------------------------------------------------------------------------------
def _settings(ws: Workspace) -> dict[str, Any]:
    return dict(ws.media_settings or {})


def _logo(db: Session, ws: Workspace, platform: str) -> tuple[ffmpeg.Logo | None, dict[str, Any]]:
    wm = _settings(ws).get("watermark") or {}
    if not wm.get("media_id"):
        return None, {}
    if wm.get("platforms") and platform not in wm["platforms"]:
        return None, {}
    try:
        logo_asset = db.get(MediaAsset, uuid.UUID(str(wm["media_id"])))
    except ValueError:
        return None, {}
    if not logo_asset or logo_asset.workspace_id != ws.id or logo_asset.kind != "image":
        return None, {}
    logo = ffmpeg.Logo(
        path=get_storage().local_path(logo_asset.storage_key),
        position=str(wm.get("position", "bottom-right")),
        opacity=float(wm.get("opacity", 0.8)),
        scale=float(wm.get("scale", 0.18)),
    )
    return logo, {
        "logo": logo_asset.sha256,
        "pos": logo.position,
        "op": logo.opacity,
        "sc": logo.scale,
    }


def video(db: Session, ws: Workspace, asset: MediaAsset, platform: str) -> Prepared:
    s = get_settings()
    loud = bool(_settings(ws).get("loudnorm", s.media_loudnorm))
    logo, logo_params = _logo(db, ws, platform)
    issues = rules.check_video(platform, MediaInfo.of(asset))
    if any(not i.fixable for i in issues):
        bad = "; ".join(i.message for i in issues if not i.fixable)
        raise RenditionError(bad, code="media_invalid")
    if not s.media_auto_fix or not ffmpeg.available():
        return _original(asset)
    if not (issues or loud or logo):
        return _original(asset)
    src = get_storage().local_path(asset.storage_key)
    has_audio = bool((asset.probe or {}).get("audio_codec"))
    params = {
        "src": asset.sha256,
        "spec": rules.render_spec("video"),
        "loudnorm": loud,
        **logo_params,
    }

    def make(out: Path) -> dict[str, Any]:
        ffmpeg.render_video(src, out, has_audio=has_audio, fps=asset.fps, loudnorm=loud, logo=logo)
        return _probe_info(out)

    r = ensure(db, asset, "video", params, make, ext=".mp4", mime="video/mp4")
    return _from_rendition(r, "video")


def image(db: Session, asset: MediaAsset, platform: str) -> Prepared:
    spec = rules.spec(platform, "image")
    target = spec.get("render")
    issues = rules.check_image(platform, MediaInfo.of(asset))
    if not target or not get_settings().media_auto_fix:
        return _original(asset)
    w, h = int(target["width"]), int(target["height"])
    if not issues and asset.width == w and asset.height == h and asset.mime == "image/jpeg":
        return _original(asset)
    src = get_storage().local_path(asset.storage_key)

    def make(out: Path) -> dict[str, Any]:
        images.render(src, out, w, h)
        return {"width": w, "height": h, "duration_ms": None}

    r = ensure(
        db,
        asset,
        f"{platform}.image",
        {"src": asset.sha256, "w": w, "h": h},
        make,
        ext=".jpg",
        mime="image/jpeg",
    )
    return _from_rendition(r, "image")


def slideshow(db: Session, ws: Workspace, post: Post, opts: dict[str, Any]) -> Prepared:
    """Carousel -> vertical video (YouTube has no image posts). Silent unless audio is given."""
    if not ffmpeg.available():
        raise RenditionError("ffmpeg is needed to turn a carousel into a video", "ffmpeg_missing")
    assets = [pm.asset for pm in sorted(post.media, key=lambda m: m.position)]
    cfg = _settings(ws)
    seconds = float(opts.get("slide_seconds") or cfg.get("slide_seconds") or 0) or None
    audio_id = opts.get("audio_media_id") or cfg.get("slideshow_audio")
    audio_asset = None
    if audio_id:
        try:
            audio_asset = db.get(MediaAsset, uuid.UUID(str(audio_id)))
        except ValueError:
            audio_asset = None
        if audio_asset and audio_asset.workspace_id != ws.id:
            audio_asset = None
    loud = bool(cfg.get("loudnorm", get_settings().media_loudnorm))
    st = get_storage()
    paths = [st.local_path(a.storage_key) for a in assets]
    audio_path = st.local_path(audio_asset.storage_key) if audio_asset else None
    params = {
        "srcs": [a.sha256 for a in assets],
        "seconds": seconds,
        "audio": audio_asset.sha256 if audio_asset else None,
        "spec": rules.render_spec("video"),
        "slides": rules.render_spec("slideshow"),
        "loudnorm": loud,
    }

    def make(out: Path) -> dict[str, Any]:
        ffmpeg.slideshow(paths, out, seconds=seconds, audio=audio_path, loudnorm=loud)
        return _probe_info(out)

    r = ensure(db, assets[0], "slideshow", params, make, ext=".mp4", mime="video/mp4")
    return _from_rendition(r, "video")


def thumbnail(db: Session, asset: MediaAsset) -> MediaRendition | None:
    if asset.kind != "video" or not ffmpeg.available():
        return None
    src = get_storage().local_path(asset.storage_key)

    def make(out: Path) -> dict[str, Any]:
        ffmpeg.thumbnail(src, out)
        w, h = images.size_of(out)
        return {"width": w, "height": h, "duration_ms": None}

    try:
        return ensure(
            db, asset, "thumbnail", {"src": asset.sha256}, make, ext=".jpg", mime="image/jpeg"
        )
    except RenditionError:
        return None


def _probe_info(path: Path) -> dict[str, Any]:
    from app.services.media import probe

    data = probe(path)
    v: dict[str, Any] = next(
        (s for s in data.get("streams", []) if s.get("codec_type") == "video"), {}
    )
    dur = (data.get("format") or {}).get("duration")
    return {
        "width": v.get("width"),
        "height": v.get("height"),
        "duration_ms": int(float(dur) * 1000) if dur else None,
    }


# --- what a publication sends ------------------------------------------------------------------
def check(post: Post, platform: str) -> list[Issue]:
    items = [MediaInfo.of(pm.asset) for pm in sorted(post.media, key=lambda m: m.position)]
    return rules.check_post(platform, post.kind, items)


def for_platform(
    db: Session, ws: Workspace, post: Post, platform: str, opts: dict[str, Any] | None = None
) -> list[Prepared]:
    """The files to send to `platform` for this post, rendering (once) what needs fixing."""
    opts = opts or {}
    ordered = [pm.asset for pm in sorted(post.media, key=lambda m: m.position)]
    blocking = [i for i in check(post, platform) if not i.fixable]
    if blocking:
        raise RenditionError("; ".join(i.message for i in blocking), code="media_invalid")
    if post.kind == "video":
        return [video(db, ws, ordered[0], platform)]
    if platform == "youtube":
        return [slideshow(db, ws, post, opts)]
    return [image(db, a, platform) for a in ordered]
