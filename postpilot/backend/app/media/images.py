"""Image renditions (Pillow): orientation fixed, metadata stripped, blurred-background fit."""

from __future__ import annotations

import os
import warnings
from pathlib import Path

from PIL import Image, ImageFilter, ImageOps

Image.MAX_IMAGE_PIXELS = 120_000_000  # ~11k x 11k; larger is refused (decompression bombs)


class ImageError(Exception):
    pass


def _open(src: Path) -> Image.Image:
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            raw = Image.open(src)
            raw.load()
    except (OSError, Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
        raise ImageError(f"can't read image: {exc}") from None
    img: Image.Image = ImageOps.exif_transpose(raw) or raw
    if img.mode not in ("RGB", "L"):
        bg = Image.new("RGB", img.size, (0, 0, 0))
        rgba = img.convert("RGBA")
        bg.paste(rgba, mask=rgba.getchannel("A"))
        return bg
    return img.convert("RGB")


def size_of(src: Path) -> tuple[int, int]:
    with Image.open(src) as img:
        t = ImageOps.exif_transpose(img) or img
        return t.size


def render(
    src: Path, dst: Path, width: int, height: int, fmt: str = "JPEG", blur: bool = True
) -> Path:
    """Fit `src` into width x height: same aspect is resized, else padded on a blurred copy."""
    img = _open(src)
    target = width / height
    ar = img.width / img.height
    if abs(ar - target) / target < 0.01:
        out = img.resize((width, height), Image.Resampling.LANCZOS)
    else:
        fg = ImageOps.contain(img, (width, height), Image.Resampling.LANCZOS)
        if blur:
            bg = ImageOps.fit(img, (width, height), Image.Resampling.LANCZOS)
            bg = bg.filter(ImageFilter.GaussianBlur(radius=max(width, height) // 40))
            bg = Image.eval(bg, lambda v: int(v * 0.85))
        else:
            bg = Image.new("RGB", (width, height), (0, 0, 0))
        bg.paste(fg, ((width - fg.width) // 2, (height - fg.height) // 2))
        out = bg
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(f".{dst.stem}.tmp{dst.suffix}")
    kw = {"quality": 90, "optimize": True} if fmt == "JPEG" else {"quality": 90}
    out.save(tmp, fmt, **kw)  # no exif= argument: metadata (GPS etc.) is dropped
    os.replace(tmp, dst)
    return dst
