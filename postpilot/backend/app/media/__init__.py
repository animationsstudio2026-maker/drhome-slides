"""Media rules and processing: platform specs, validation, ffmpeg and image renditions."""

from __future__ import annotations

from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any

import yaml

SPECS_PATH = Path(__file__).with_name("platform_specs.yaml")


@cache
def specs() -> dict[str, Any]:
    data: dict[str, Any] = yaml.safe_load(SPECS_PATH.read_text())
    return data


def spec(platform: str, kind: str) -> dict[str, Any]:
    out: dict[str, Any] = specs().get(platform, {}).get(kind, {})
    return out


def render_spec(kind: str = "video") -> dict[str, Any]:
    out: dict[str, Any] = specs()["render"][kind]
    return out


@dataclass(frozen=True)
class Issue:
    code: str
    message: str
    fixable: bool  # True: the rendition fixes it; False: the user has to change the media

    def as_dict(self) -> dict[str, Any]:
        return {"code": self.code, "message": self.message, "fixable": self.fixable}


@dataclass
class MediaInfo:
    """What validation needs to know about one file (built from MediaAsset or a fresh probe)."""

    kind: str  # video | image
    width: int | None = None
    height: int | None = None
    duration_ms: int | None = None
    fps: float | None = None
    size: int | None = None
    video_codec: str | None = None
    audio_codec: str | None = None
    audio_rate: int | None = None
    pix_fmt: str | None = None
    bit_rate: int | None = None
    image_format: str | None = None  # jpeg | png | webp

    @classmethod
    def of(cls, asset: Any) -> MediaInfo:
        p = asset.probe or {}
        fmt = None
        if asset.kind == "image":
            name = (asset.mime or asset.filename or "").lower()
            fmt = next((f for f in ("jpeg", "png", "webp") if f in name), None)
            if fmt is None and name.endswith((".jpg", "jpg")):
                fmt = "jpeg"
        return cls(
            kind=asset.kind,
            width=asset.width,
            height=asset.height,
            duration_ms=asset.duration_ms,
            fps=asset.fps,
            size=asset.size,
            video_codec=p.get("video_codec"),
            audio_codec=p.get("audio_codec"),
            audio_rate=p.get("audio_rate"),
            pix_fmt=p.get("pix_fmt"),
            bit_rate=p.get("bit_rate"),
            image_format=fmt,
        )


def check_video(platform: str, m: MediaInfo) -> list[Issue]:
    s = spec(platform, "video")
    out: list[Issue] = []
    dur = (m.duration_ms or 0) / 1000
    if m.duration_ms is not None and dur > s.get("max_duration_s", 1e9):
        out.append(
            Issue(
                "too_long",
                f"{dur:.1f}s is longer than {platform}'s {s['max_duration_s']}s maximum; "
                "trim it (PostPilot never cuts silently)",
                False,
            )
        )
    if m.duration_ms is not None and dur < s.get("min_duration_s", 0):
        out.append(Issue("too_short", f"{dur:.1f}s is shorter than {s['min_duration_s']}s", False))
    if m.width and m.height:
        if s.get("aspect") == "vertical_or_square" and m.width > m.height:
            out.append(Issue("landscape", "Landscape video; padded to vertical 9:16", True))
        elif abs(m.width / m.height - 9 / 16) > 0.02:
            out.append(Issue("aspect", f"{m.width}x{m.height} is not 9:16; padded", True))
        if m.width > s.get("max_width", 1e9):
            out.append(Issue("too_wide", f"Wider than {s['max_width']} px; scaled", True))
        if m.height < s.get("min_height", 0):
            out.append(Issue("too_small", f"Lower than {s['min_height']} px; scaled up", True))
    if m.fps and not (s.get("fps_min", 0) <= m.fps <= s.get("fps_max", 1e9)):
        out.append(Issue("fps", f"{m.fps:g} fps is outside 23-60; converted", True))
    if m.video_codec and s.get("codecs") and m.video_codec not in s["codecs"]:
        out.append(Issue("codec", f"{m.video_codec} isn't accepted; re-encoded to H.264", True))
    if m.audio_codec and s.get("audio_codecs") and m.audio_codec not in s["audio_codecs"]:
        out.append(Issue("audio_codec", f"{m.audio_codec} audio re-encoded to AAC", True))
    if m.audio_rate and m.audio_rate > s.get("max_audio_rate", 1e9):
        out.append(Issue("audio_rate", f"{m.audio_rate} Hz audio resampled to 48 kHz", True))
    if m.pix_fmt and m.pix_fmt != "yuv420p":
        out.append(Issue("pix_fmt", f"{m.pix_fmt} converted to yuv420p", True))
    if m.size and m.size > s.get("max_size_mb", 1e9) * 1024 * 1024:
        out.append(Issue("too_big", f"Larger than {s['max_size_mb']} MB; re-encoded", True))
    return out


def check_image(platform: str, m: MediaInfo) -> list[Issue]:
    s = spec(platform, "image")
    out: list[Issue] = []
    if not s:
        return out
    if m.image_format and m.image_format not in s.get("formats", [m.image_format]):
        out.append(Issue("format", f"{m.image_format} converted to JPEG", True))
    if m.width and m.height:
        ar = m.width / m.height
        if not (s.get("min_aspect", 0) <= ar <= s.get("max_aspect", 1e9)):
            out.append(
                Issue("aspect", f"{m.width}x{m.height} is outside {platform}'s range; padded", True)
            )
        if m.width > s.get("max_width", 1e9) or m.width < s.get("min_width", 0):
            out.append(Issue("width", f"{m.width} px wide; resized", True))
    if m.size and m.size > s.get("max_size_mb", 1e9) * 1024 * 1024:
        out.append(Issue("too_big", f"Larger than {s['max_size_mb']} MB; recompressed", True))
    return out


def check_post(platform: str, kind: str, items: list[MediaInfo]) -> list[Issue]:
    """Issues for posting these media items (in order) to `platform`."""
    if kind == "video":
        return check_video(platform, items[0]) if items else []
    if platform == "youtube":
        if not specs()["youtube"].get("carousel_as_video"):
            return [Issue("no_images", "YouTube can't post image carousels", False)]
        return []  # rendered as a slideshow Short
    c = spec(platform, "carousel")
    out: list[Issue] = []
    if len(items) < c.get("min_items", 1):
        out.append(Issue("too_few", f"{platform} needs at least {c['min_items']} images", False))
    if len(items) > c.get("max_items", 1e9):
        out.append(
            Issue("too_many", f"{platform} allows at most {c['max_items']} images per post", False)
        )
    for i, m in enumerate(items):
        out.extend(
            Issue(x.code, f"Image {i + 1}: {x.message}", x.fixable)
            for x in check_image(platform, m)
        )
    return out
