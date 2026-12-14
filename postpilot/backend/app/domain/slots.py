"""Wall-clock slots -> UTC instants, DST-safe.

Rules (PLAN.md 4.5):
- a nonexistent local time (spring-forward gap) moves to the first valid minute after it;
- an ambiguous local time (fall back) uses the first occurrence (fold=0).
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

# Default template (wealth/PLAN.md): weekdays 07:30/13:00/18:30, weekends 09:30/13:30/18:30.
WEEKDAY_TIMES = ("07:30", "13:00", "18:30")
WEEKEND_TIMES = ("09:30", "13:30", "18:30")
# Small offsets so the three platforms don't all post in the same minute.
DEFAULT_OFFSETS = {"tiktok": 0, "instagram": 15, "youtube": 30}


def default_template() -> list[tuple[int, str]]:
    """(weekday Mon=0..Sun=6, "HH:MM") for 3 slots a day."""
    out = []
    for wd in range(7):
        for t in WEEKEND_TIMES if wd >= 5 else WEEKDAY_TIMES:
            out.append((wd, t))
    return out


def parse_hhmm(s: str) -> time:
    hh, _, mm = s.strip().partition(":")
    h, m = int(hh), int(mm or 0)
    if not (0 <= h < 24 and 0 <= m < 60):
        raise ValueError(f"bad time {s!r}")
    return time(h, m)


def to_utc(day: date, at: time, tz: ZoneInfo) -> datetime:
    """Local wall time on a day -> UTC, applying the DST rules above."""
    local = datetime.combine(day, at, tzinfo=tz).replace(fold=0)
    # A nonexistent time doesn't round-trip through UTC.
    back = local.astimezone(UTC).astimezone(tz)
    if back.replace(tzinfo=None) != local.replace(tzinfo=None):
        probe = local.replace(tzinfo=None)
        while True:
            probe += timedelta(minutes=1)
            cand = probe.replace(tzinfo=tz)
            if cand.astimezone(UTC).astimezone(tz).replace(tzinfo=None) == probe:
                return cand.astimezone(UTC)
    return local.astimezone(UTC)


@dataclass(frozen=True)
class Slot:
    at: datetime  # UTC
    local_day: date
    local_time: str


def iter_slots(
    template: Iterable[tuple[int, str]],
    tz: ZoneInfo,
    start: datetime,
    end: datetime,
    offset_minutes: int = 0,
) -> Iterator[Slot]:
    """Every template slot (plus offset) with start <= at < end, in time order."""
    by_day: dict[int, list[time]] = {}
    for wd, t in template:
        by_day.setdefault(wd, []).append(parse_hhmm(t))
    for times in by_day.values():
        times.sort()
    if not by_day:
        return
    off = timedelta(minutes=offset_minutes)
    day = (start - off - timedelta(days=1)).astimezone(tz).date()
    last = (end - off + timedelta(days=1)).astimezone(tz).date()
    while day <= last:
        for tm in by_day.get(day.weekday(), []):
            at = to_utc(day, tm, tz) + off
            if start <= at < end:
                yield Slot(at=at, local_day=day, local_time=tm.strftime("%H:%M"))
        day += timedelta(days=1)


def local_day(at: datetime, tz: ZoneInfo) -> date:
    return at.astimezone(tz).date()


def day_bounds(day: date, tz: ZoneInfo) -> tuple[datetime, datetime]:
    """UTC [start, end) of a local calendar day (23 or 25 hours on DST days)."""
    return to_utc(day, time(0, 0), tz), to_utc(day + timedelta(days=1), time(0, 0), tz)


def spread(start: datetime, end: datetime, n: int, min_gap: timedelta) -> list[datetime]:
    """n instants spread evenly over [start, end), min_gap apart (fewer if they don't fit)."""
    if n <= 0 or end <= start:
        return []
    span = end - start
    step = span / n
    if step < min_gap:
        n = max(1, int(span / min_gap)) if min_gap.total_seconds() > 0 else n
        step = span / n
    return [start + step * i + step / 2 for i in range(n)]
