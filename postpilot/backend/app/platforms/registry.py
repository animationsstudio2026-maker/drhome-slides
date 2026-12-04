"""Pick the adapter for an account: the mock in dry-run, the real adapter when live."""

from __future__ import annotations

from collections.abc import Callable

from app.platforms.base import Platform, PlatformAdapter
from app.platforms.mock import MockAdapter

_REAL: dict[Platform, Callable[[], PlatformAdapter]] = {}


def register(platform: Platform, factory: Callable[[], PlatformAdapter]) -> None:
    _REAL[platform] = factory


def get_adapter(platform: Platform | str, *, dry_run: bool) -> PlatformAdapter:
    p = Platform(platform)
    if dry_run or p not in _REAL:
        return MockAdapter(p)
    return _REAL[p]()
