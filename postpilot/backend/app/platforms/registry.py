"""Pick the adapter for an account: the mock in dry-run, the real adapter when live."""

from __future__ import annotations

from collections.abc import Callable

from app.platforms.base import Platform, PlatformAdapter
from app.platforms.mock import MockAdapter

_REAL: dict[Platform, Callable[[], PlatformAdapter]] = {}
_loaded = False


def register(platform: Platform, factory: Callable[[], PlatformAdapter]) -> None:
    _REAL[platform] = factory


def load_builtin() -> None:
    """Register the adapters that ship with PostPilot (idempotent)."""
    global _loaded
    if _loaded:
        return
    from app.platforms.instagram import InstagramAdapter
    from app.platforms.tiktok import TikTokAdapter
    from app.platforms.youtube import YouTubeAdapter

    register(Platform.YOUTUBE, YouTubeAdapter)
    register(Platform.INSTAGRAM, InstagramAdapter)
    register(Platform.TIKTOK, TikTokAdapter)
    _loaded = True


def is_registered(platform: Platform | str) -> bool:
    load_builtin()
    return Platform(platform) in _REAL


def get_adapter(platform: Platform | str, *, dry_run: bool) -> PlatformAdapter:
    p = Platform(platform)
    if dry_run:
        return MockAdapter(p)
    load_builtin()
    if p not in _REAL:
        return MockAdapter(p)
    return _REAL[p]()
