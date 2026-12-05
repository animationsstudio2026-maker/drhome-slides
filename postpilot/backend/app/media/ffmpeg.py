"""ffmpeg, sandboxed: file protocol only, a timeout, CPU/file-size limits, lower priority.

Every function writes to a temporary file beside `dst` and renames it when ffmpeg succeeds, so a
crash never leaves a half-written rendition in place.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.core.config import get_settings
from app.media import render_spec


class FFmpegError(Exception):
    pass


def available() -> bool:
    return bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


def _limits() -> None:  # pragma: no cover - runs in the child process
    import resource

    s = get_settings()
    os.nice(10)
    cpu = int(s.ffmpeg_timeout_s * max(os.cpu_count() or 1, 1))
    resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu + 5))
    fsize = s.ffmpeg_max_output_mb * 1024 * 1024
    resource.setrlimit(resource.RLIMIT_FSIZE, (fsize, fsize))


def inp(path: Path | str, *pre: str) -> list[str]:
    """An input restricted to the local file protocol."""
    return [*pre, "-protocol_whitelist", "file", "-i", str(path)]


def duration(src: Path) -> float | None:
    exe = shutil.which("ffprobe")
    if not exe:
        return None
    try:
        res = subprocess.run(  # noqa: S603
            [exe, "-v", "error", "-protocol_whitelist", "file", "-show_entries",
             "format=duration", "-of", "default=nw=1:nk=1", str(src)],
            capture_output=True, timeout=60, check=False,
        )  # fmt: skip
        return float(res.stdout.strip()) if res.returncode == 0 else None
    except (ValueError, subprocess.TimeoutExpired):
        return None


def run(args: Sequence[str], timeout: float | None = None) -> subprocess.CompletedProcess[bytes]:
    exe = shutil.which("ffmpeg")
    if not exe:
        raise FFmpegError("ffmpeg is not installed")
    t = timeout or get_settings().ffmpeg_timeout_s
    try:
        res = subprocess.run(  # noqa: S603 - argv list, no shell
            [exe, "-hide_banner", "-nostdin", "-y", "-loglevel", "error", *args],
            capture_output=True,
            timeout=t,
            check=False,
            preexec_fn=_limits if os.name == "posix" else None,
        )
    except subprocess.TimeoutExpired:
        raise FFmpegError(f"ffmpeg took longer than {t:.0f}s") from None
    if res.returncode != 0:
        raise FFmpegError(res.stderr.decode(errors="replace")[-800:] or "ffmpeg failed")
    return res


def _commit(tmp: Path, dst: Path) -> Path:
    os.replace(tmp, dst)
    return dst


def _tmp(dst: Path) -> Path:
    dst.parent.mkdir(parents=True, exist_ok=True)
    return dst.with_name(f".{dst.stem}.tmp{dst.suffix}")


def fit(label_in: str, label_out: str, w: int, h: int, blur: bool = True) -> str:
    """Fit into w x h: blurred, cropped copy as background, the whole frame centred on top."""
    if not blur:
        return (
            f"[{label_in}]scale={w}:{h}:force_original_aspect_ratio=decrease,"
            f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:color=black,setsar=1[{label_out}]"
        )
    return (
        f"[{label_in}]split=2[{label_out}_a][{label_out}_b];"
        f"[{label_out}_a]scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},"
        f"boxblur=luma_radius=40:luma_power=2,eq=brightness=-0.08[{label_out}_bg];"
        f"[{label_out}_b]scale={w}:{h}:force_original_aspect_ratio=decrease[{label_out}_fg];"
        f"[{label_out}_bg][{label_out}_fg]overlay=(W-w)/2:(H-h)/2,setsar=1[{label_out}]"
    )


_LOUD = re.compile(r"\{[^{}]*\"input_i\"[^{}]*\}", re.S)


def measure_loudness(src: Path) -> dict[str, Any] | None:
    """First loudnorm pass. None when the file has no audio or ffmpeg can't measure it."""
    r = render_spec("video")
    exe = shutil.which("ffmpeg")
    if not exe:
        return None
    try:
        res = subprocess.run(  # noqa: S603
            [
                exe,
                "-hide_banner",
                "-nostdin",
                *inp(src),
                "-vn",
                "-af",
                f"loudnorm=I={r['loudness_lufs']}:TP={r['true_peak_db']}:LRA=11:print_format=json",
                "-f",
                "null",
                "-",
            ],
            capture_output=True,
            timeout=get_settings().ffmpeg_timeout_s,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return None
    m = _LOUD.search(res.stderr.decode(errors="replace"))
    if res.returncode != 0 or not m:
        return None
    data: dict[str, Any] = json.loads(m.group(0))
    if data.get("input_i") in ("-inf", None):
        return None  # silent track: nothing to normalise
    return data


def _loudnorm_filter(measured: dict[str, Any] | None) -> str:
    r = render_spec("video")
    base = f"loudnorm=I={r['loudness_lufs']}:TP={r['true_peak_db']}:LRA=11"
    if not measured:
        return base
    return (
        f"{base}:measured_I={measured['input_i']}:measured_TP={measured['input_tp']}"
        f":measured_LRA={measured['input_lra']}:measured_thresh={measured['input_thresh']}"
        f":offset={measured['target_offset']}:linear=true"
    )


@dataclass
class Logo:
    path: Path
    position: str = "bottom-right"  # top-left | top-right | bottom-left | bottom-right | center
    opacity: float = 0.8
    scale: float = 0.18  # logo width as a share of the video width
    margin: int = 48

    def xy(self) -> tuple[str, str]:
        m = self.margin
        return {
            "top-left": (f"{m}", f"{m}"),
            "top-right": (f"W-w-{m}", f"{m}"),
            "bottom-left": (f"{m}", f"H-h-{m}"),
            "bottom-right": (f"W-w-{m}", f"H-h-{m}"),
            "center": ("(W-w)/2", "(H-h)/2"),
        }.get(self.position, (f"W-w-{m}", f"H-h-{m}"))


def _encode_args(fps: float) -> list[str]:
    r = render_spec("video")
    preset = get_settings().ffmpeg_preset
    return [
        "-c:v", "libx264", "-profile:v", "high", "-preset", preset, "-crf", str(r["crf"]),
        "-maxrate", f"{r['maxrate_kbps']}k", "-bufsize", f"{r['maxrate_kbps'] * 2}k",
        "-pix_fmt", "yuv420p", "-r", f"{fps:g}", "-fps_mode", "cfr",
        "-c:a", "aac", "-b:a", f"{r['audio_kbps']}k", "-ar", str(r["audio_rate"]), "-ac", "2",
        "-movflags", "+faststart",
    ]  # fmt: skip


def target_fps(src_fps: float | None) -> float:
    r = render_spec("video")
    if src_fps and r["fps_min"] <= src_fps <= r["fps_max"]:
        return round(src_fps, 3)
    if src_fps and src_fps > r["fps_max"]:
        return float(r["fps_max"])
    return float(r["fps_default"])


def render_video(
    src: Path,
    dst: Path,
    *,
    has_audio: bool,
    fps: float | None,
    duration_s: float | None = None,
    loudnorm: bool = True,
    logo: Logo | None = None,
) -> Path:
    """Platform-safe vertical video: 1080x1920 H.264 High CFR, AAC 48 kHz stereo, -14 LUFS."""
    r = render_spec("video")
    w, h = r["width"], r["height"]
    out_fps = target_fps(fps)
    duration_s = duration_s or duration(src)
    args = inp(src)
    chains = [fit("0:v", "fit", w, h)]
    vlast = "fit"
    n = 1
    if logo:
        args += inp(logo.path)
        x, y = logo.xy()
        chains.append(
            f"[{n}:v]scale={int(w * logo.scale)}:-1,format=rgba,"
            f"colorchannelmixer=aa={logo.opacity:.2f}[logo];[{vlast}][logo]overlay={x}:{y}[wm]"
        )
        vlast = "wm"
        n += 1
    chains.append(f"[{vlast}]fps={out_fps:g},format=yuv420p[v]")
    if has_audio:
        measured = measure_loudness(src) if loudnorm else None
        af = "aresample=48000"
        if loudnorm:
            af += f",{_loudnorm_filter(measured)},aresample=48000"
        # apad: a short soundtrack is padded with silence; the video length always wins.
        pad = ",apad" if duration_s else ""  # only with a known length to stop at
        chains.append(f"[0:a]{af},aformat=channel_layouts=stereo{pad}[a]")
        amap = "[a]"
    else:
        args += ["-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo"]
        amap = f"{n}:a"
    tmp = _tmp(dst)
    run(
        [
            *args, "-filter_complex", ";".join(chains), "-map", "[v]", "-map", amap,
            *_encode_args(out_fps),
            # The video's own length, always: padded/silent audio never makes it longer or
            # shorter (-shortest with apad inside filter_complex never ends).
            *(["-t", f"{duration_s:.3f}"] if duration_s else ["-shortest"]),
            "-map_metadata", "-1", str(tmp),
        ]
    )  # fmt: skip
    return _commit(tmp, dst)


def slideshow(
    images: Sequence[Path],
    dst: Path,
    *,
    seconds: float | None = None,
    audio: Path | None = None,
    loudnorm: bool = True,
) -> Path:
    """Images -> vertical video, each shown `seconds` with a short fade. Silent unless `audio`."""
    if not images:
        raise FFmpegError("a slideshow needs at least one image")
    r = render_spec("video")
    ss = render_spec("slideshow")
    sec = float(seconds or ss["seconds_per_slide"])
    fade = min(float(ss["fade_seconds"]), sec / 3)
    w, h, fps = r["width"], r["height"], float(r["fps_default"])
    args: list[str] = []
    chains: list[str] = []
    for i, img in enumerate(images):
        args += inp(img, "-loop", "1", "-framerate", f"{fps:g}", "-t", f"{sec:g}")
        chains.append(fit(f"{i}:v", f"f{i}", w, h))
        chains.append(
            f"[f{i}]fps={fps:g},format=yuv420p,fade=t=in:st=0:d={fade:g},"
            f"fade=t=out:st={sec - fade:g}:d={fade:g}[s{i}]"
        )
    joined = "".join(f"[s{i}]" for i in range(len(images)))
    chains.append(f"{joined}concat=n={len(images)}:v=1:a=0[v]")
    n = len(images)
    if audio:
        args += inp(audio)
        af = "aresample=48000"
        if loudnorm:
            af += f",{_loudnorm_filter(measure_loudness(audio))},aresample=48000"
        chains.append(f"[{n}:a]{af},aformat=channel_layouts=stereo,apad[a]")
        amap = "[a]"
    else:
        args += ["-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo"]
        amap = f"{n}:a"
    tmp = _tmp(dst)
    run(
        [
            *args, "-filter_complex", ";".join(chains), "-map", "[v]", "-map", amap,
            *_encode_args(fps), "-t", f"{sec * len(images):g}", "-map_metadata", "-1", str(tmp),
        ]
    )  # fmt: skip
    return _commit(tmp, dst)


def thumbnail(src: Path, dst: Path, at_s: float | None = None) -> Path:
    """A representative frame (ffmpeg's `thumbnail` filter), or the frame at `at_s`."""
    tmp = _tmp(dst)
    if at_s is not None:
        run([*inp(src, "-ss", f"{at_s:g}"), "-frames:v", "1", "-q:v", "3", str(tmp)])
    else:
        run(
            [
                *inp(src),
                "-vf",
                "thumbnail=n=60,scale=720:-2",
                "-frames:v",
                "1",
                "-q:v",
                "3",
                str(tmp),
            ]
        )
    return _commit(tmp, dst)
