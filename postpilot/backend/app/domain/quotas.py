"""Platform quota buckets (PLAN.md 4.4). Defaults follow the current docs and can be overridden
with QUOTA_OVERRIDES. A platform 'quota exceeded' answer always wins over our own count."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

PT = ZoneInfo("America/Los_Angeles")

# Bucket limits per window, and what one publish reserves.
DEFAULTS: dict[str, dict[str, int]] = {
    # Google Cloud project: 10,000 shared units/day, plus a separate videos.insert bucket
    # (default 100 calls/day). videos.insert ~100 units, verify (videos.list) 1, comment 50.
    "youtube": {"uploads": 100, "units": 10_000},
}
PUBLISH_COST: dict[str, dict[str, int]] = {
    "youtube": {"uploads": 1, "units": 151},
}


@dataclass(frozen=True)
class Window:
    start: datetime
    end: datetime


def window(platform: str, now: datetime) -> Window:
    """The quota window containing `now` (YouTube: the Pacific calendar day)."""
    if platform == "youtube":
        local = now.astimezone(PT)
        start = datetime.combine(local.date(), time(0, 0), tzinfo=PT)
        end = datetime.combine(local.date() + timedelta(days=1), time(0, 0), tzinfo=PT)
        return Window(start.astimezone(ZoneInfo("UTC")), end.astimezone(ZoneInfo("UTC")))
    raise KeyError(platform)


def limits(platform: str, overrides: dict[str, dict[str, int]] | None = None) -> dict[str, int]:
    out = dict(DEFAULTS.get(platform, {}))
    out.update((overrides or {}).get(platform, {}))
    return out


def tracked(platform: str) -> bool:
    return platform in DEFAULTS
