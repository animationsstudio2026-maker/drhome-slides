"""AI captions with Claude (Anthropic SDK): per-platform title, caption, hashtags, first comment.

- Structured outputs (`messages.parse` + a Pydantic model), then our own validators enforce every
  platform limit, so a model mistake can never produce a post the platform rejects.
- The system prompt is frozen text plus the workspace's brand voice, cached (`cache_control`), so
  repeated calls for one workspace only pay for the per-post part.
- Claude sees the post: up to 3 keyframes of a video, or up to 4 slides of a carousel, plus the
  internal title, tags, campaign and any notes/captions already written.
- Without ANTHROPIC_API_KEY nothing calls out; `generate` raises `ai_not_configured`.
"""

from __future__ import annotations

import base64
import re
import tempfile
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.errors import Problem
from app.core.logging import get_logger
from app.core.timeutil import utcnow
from app.db.models import MediaAsset, Post, PostMedia, Workspace
from app.services import audit, posts
from app.storage import get_storage

log = get_logger(__name__)

PLATFORMS = ("youtube", "instagram", "tiktok")
HASHTAG_LIMITS = {"youtube": 5, "instagram": 15, "tiktok": 8}
MAX_FRAMES = 3
MAX_SLIDES = 4
_TAG = re.compile(r"[^\w]", re.UNICODE)

SYSTEM = """\
You write captions for short-form social posts: YouTube Shorts, Instagram Reels/carousels and
TikTok. You get frames or slides from the post and notes from its creator, and you return one
caption set per requested platform.

Platform rules:
- youtube: `title` is required, at most 100 characters, front-load the hook, no clickbait the
  video doesn't deliver. `caption` is the description: 1-3 short lines. At most 5 hashtags;
  include "shorts" only if it fits naturally.
- instagram: no title. `caption` up to ~150 words: a hook line, value, then a call to action
  (save, share, comment). Up to 15 relevant hashtags, mixing broad and niche.
- tiktok: no title. `caption` one or two punchy lines. 3-8 hashtags.
- `first_comment`: optional, only when a link-in-bio/CTA or extra context helps (YouTube and
  Instagram only; TikTok has none).

Always:
- Describe only what is actually in the frames/slides and notes. Never invent facts, numbers,
  prices, guarantees or claims; if the notes make a claim, keep it as stated.
- Hashtags: words only, without the # sign, no spaces, no duplicates, no banned/spammy tags
  (no "follow4follow", "like4like", "viral" spam stacks).
- Write in the language of the creator's notes (English if there are none).
- Follow the brand voice below when one is given.
"""


class PlatformCaption(BaseModel):
    title: str | None = Field(None, description="YouTube only")
    caption: str
    hashtags: list[str] = Field(default_factory=list)
    first_comment: str | None = None


class CaptionSet(BaseModel):
    youtube: PlatformCaption | None = None
    instagram: PlatformCaption | None = None
    tiktok: PlatformCaption | None = None


def configured() -> bool:
    return bool(get_settings().anthropic_api_key)


def _client() -> Any:
    """The Anthropic client (patched in tests)."""
    import anthropic

    return anthropic.Anthropic(api_key=get_settings().anthropic_api_key, max_retries=3)


def _voice(ws: Workspace) -> str:
    bv = ws.brand_voice or {}
    parts = []
    for key, label in (
        ("description", "Brand"),
        ("audience", "Audience"),
        ("tone", "Tone"),
        ("do", "Always"),
        ("dont", "Never"),
        ("examples", "Example captions"),
    ):
        v = bv.get(key)
        if isinstance(v, list):
            v = "\n".join(f"- {x}" for x in v)
        if v:
            parts.append(f"{label}: {v}")
    if bv.get("hashtags"):
        parts.append("Brand hashtags to include where relevant: " + ", ".join(bv["hashtags"]))
    return "Brand voice:\n" + "\n".join(parts) if parts else "Brand voice: none given."


# --- media -> images -----------------------------------------------------------------------------
def _assets(db: Session, post: Post) -> list[MediaAsset]:
    rows = db.execute(
        select(MediaAsset)
        .join(PostMedia, PostMedia.asset_id == MediaAsset.id)
        .where(PostMedia.post_id == post.id)
        .order_by(PostMedia.position)
    ).scalars()
    return list(rows)


def _jpeg_b64(path: Path) -> str:
    return base64.standard_b64encode(path.read_bytes()).decode()


def frames(db: Session, post: Post | None, assets: list[MediaAsset] | None = None) -> list[str]:
    """Base64 JPEGs: keyframes of a video (10/50/90%) or the first slides of a carousel."""
    from app.media import ffmpeg, images

    out: list[str] = []
    storage = get_storage()
    with tempfile.TemporaryDirectory(prefix="pp-ai-") as tmp:
        for asset in assets if assets is not None else _assets(db, post) if post else []:
            src = Path(storage.local_path(asset.storage_key))
            try:
                if asset.kind == "video" and ffmpeg.available():
                    dur = (asset.duration_ms or 0) / 1000
                    points = [dur * f for f in (0.1, 0.5, 0.9)] if dur else [None]
                    for i, at in enumerate(points[:MAX_FRAMES]):
                        dst = Path(tmp) / f"{asset.id}-{i}.jpg"
                        ffmpeg.thumbnail(src, dst, at)
                        small = Path(tmp) / f"{asset.id}-{i}s.jpg"
                        images.render(dst, small, 576, 1024, blur=False)
                        out.append(_jpeg_b64(small))
                elif asset.kind == "image" and len(out) < MAX_SLIDES:
                    dst = Path(tmp) / f"{asset.id}.jpg"
                    images.render(src, dst, 768, 960, blur=False)
                    out.append(_jpeg_b64(dst))
            except Exception as exc:  # a frame is a nice-to-have, never a blocker
                log.warning("ai.frame_failed", asset_id=str(asset.id), error=str(exc)[:200])
            if len(out) >= MAX_SLIDES:
                break
    return out


# --- validation ----------------------------------------------------------------------------------
def clean_tags(tags: list[str], platform: str) -> list[str]:
    seen: list[str] = []
    for t in tags:
        t = _TAG.sub("", t.lstrip("#").strip())
        if t and t.lower() not in {s.lower() for s in seen}:
            seen.append(t)
    return seen[: HASHTAG_LIMITS[platform]]


def _cut(text: str, n: int) -> str:
    text = text.strip()
    if len(text) <= n:
        return text
    cut = text[: n - 1].rsplit(" ", 1)[0].rstrip(",;:-")
    return cut + "…"


def enforce(platform: str, c: PlatformCaption) -> dict[str, Any]:
    """Clamp a model's caption to the platform's hard limits (never trust the model on limits)."""
    lim = posts.LIMITS.get(platform, {})
    tags = clean_tags(c.hashtags, platform)
    out: dict[str, Any] = {"caption": c.caption.strip(), "hashtags": tags}
    if platform == "youtube":
        out["title"] = _cut(c.title or c.caption.split("\n")[0], lim.get("title", 100))
    max_caption = lim.get("caption", 2200)
    tag_room = sum(len(t) + 2 for t in tags) + 2
    out["caption"] = _cut(out["caption"], max(50, max_caption - tag_room))
    if c.first_comment and platform != "tiktok":
        out["first_comment"] = _cut(c.first_comment, 2200)
    return out


# --- generate ------------------------------------------------------------------------------------
def _context(db: Session, post: Post) -> str:
    notes = []
    if post.title_internal:
        notes.append(f"Working title: {post.title_internal}")
    if post.tags:
        notes.append("Tags: " + ", ".join(post.tags))
    if post.campaign:
        notes.append(f"Campaign: {post.campaign}")
    for v in post.variants:
        if v.caption or v.title:
            notes.append(f"Existing {v.platform} text: {v.title or ''} {v.caption}".strip())
    names = [a.filename for a in _assets(db, post) if a.filename]
    if names:
        notes.append("Files: " + ", ".join(names[:10]))
    return "\n".join(notes) or "No notes."


def _require_key() -> None:
    if not configured():
        raise Problem(
            503,
            "ai_not_configured",
            "AI captions need an Anthropic API key",
            hint="Set ANTHROPIC_API_KEY in .env and restart (SETUP.md -> AI captions).",
        )


def ask(
    ws: Workspace,
    images: list[str],
    notes: str,
    wanted: list[str],
    instructions: str | None = None,
    *,
    ref: str = "",
) -> dict[str, dict[str, Any]]:
    """One Claude call: captions for `wanted` platforms, already clamped to their limits."""
    _require_key()
    content: list[dict[str, Any]] = [
        {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": f}}
        for f in images
    ]
    text = f"Write captions for: {', '.join(wanted)}.\n\nCreator notes:\n{notes}"
    if instructions:
        text += f"\n\nExtra instructions for this post: {instructions}"
    content.append({"type": "text", "text": text})
    import anthropic

    try:
        resp = _client().messages.parse(
            model=get_settings().anthropic_model,
            max_tokens=4000,
            output_config={"effort": "low"},
            system=[
                {"type": "text", "text": SYSTEM},
                {"type": "text", "text": _voice(ws), "cache_control": {"type": "ephemeral"}},
            ],
            messages=[{"role": "user", "content": content}],
            output_format=CaptionSet,
        )
    except anthropic.APIError as exc:
        log.warning("ai.failed", ref=ref, error=str(exc)[:300])
        raise Problem(
            502, "ai_failed", "Claude couldn't write captions right now", hint=str(exc)[:200]
        ) from None
    parsed: CaptionSet | None = resp.parsed_output
    if parsed is None:
        raise Problem(502, "ai_failed", "Claude returned no captions", hint=str(resp.stop_reason))
    result: dict[str, dict[str, Any]] = {}
    for p in wanted:
        c = getattr(parsed, p)
        if c is not None and c.caption.strip():
            result[p] = enforce(p, c)
    usage = getattr(resp, "usage", None)
    log.info(
        "ai.captions",
        ref=ref,
        platforms=list(result),
        cached=getattr(usage, "cache_read_input_tokens", None),
    )
    return result


def _wanted(platforms: list[str] | None) -> list[str]:
    return [p for p in (platforms or list(PLATFORMS)) if p in PLATFORMS]


def generate(
    db: Session,
    ws: Workspace,
    post: Post,
    platforms: list[str] | None = None,
    *,
    instructions: str | None = None,
    actor: audit.Actor | None = None,
    save: bool = True,
) -> dict[str, dict[str, Any]]:
    """Write captions for `platforms` (default: all three) and save them as the post's variants."""
    _require_key()
    result = ask(
        ws, frames(db, post), _context(db, post), _wanted(platforms), instructions, ref=str(post.id)
    )
    if save and result:
        posts.set_variants(db, post, result, actor or audit.Actor.system("ai"))
        post.ai_generated = True
        post.ai_status = "done"
        db.commit()
    return result


def for_media(
    db: Session,
    ws: Workspace,
    media_ids: list[Any],
    *,
    title: str | None = None,
    platforms: list[str] | None = None,
    instructions: str | None = None,
) -> dict[str, dict[str, Any]]:
    """Captions for media that isn't a post yet (the Compose page); nothing is saved."""
    _require_key()
    assets = [db.get(MediaAsset, m) for m in media_ids]
    found = [a for a in assets if a is not None and a.workspace_id == ws.id]
    if not found:
        raise Problem(404, "media_not_found", "None of that media exists in this workspace")
    notes = "\n".join(
        x
        for x in (
            f"Working title: {title}" if title else "",
            "Files: " + ", ".join(a.filename for a in found if a.filename),
        )
        if x
    )
    return ask(
        ws,
        frames(db, None, found),
        notes or "No notes.",
        _wanted(platforms),
        instructions,
        ref="compose",
    )


def auto_enabled(ws: Workspace) -> bool:
    return configured() and bool((ws.brand_voice or {}).get("auto_captions", True))


def needs_captions(post: Post) -> bool:
    return not any((v.caption or "").strip() or (v.title or "").strip() for v in post.variants)


def autocaption_pending(db: Session, limit: int = 20) -> dict[str, int]:
    """Autopilot step: posts with no caption at all get AI captions (once)."""
    from datetime import timedelta

    out = {"done": 0, "failed": 0}
    if not configured():
        return out
    since = utcnow() - timedelta(days=14)
    for post in db.scalars(
        select(Post)
        .where(Post.ai_status.is_(None), Post.created_at >= since)
        .order_by(Post.created_at)
        .limit(limit * 3)
    ):
        ws = db.get(Workspace, post.workspace_id)
        if ws is None or not auto_enabled(ws):
            continue
        if not needs_captions(post):
            post.ai_status = "skipped"
            db.commit()
            continue
        try:
            generate(db, ws, post)
            out["done"] += 1
        except Problem as exc:
            db.rollback()
            post.ai_status = "failed"
            db.commit()
            out["failed"] += 1
            log.warning("ai.autocaption_failed", post_id=str(post.id), error=exc.detail)
        if out["done"] + out["failed"] >= limit:
            break
    return out
