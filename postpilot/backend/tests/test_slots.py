"""Slot math: DST rules for the 2027 transitions, plus property tests."""

from __future__ import annotations

import itertools
from collections import Counter
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from hypothesis import given, settings
from hypothesis import strategies as st

from app.domain import quotas
from app.domain import slots as sl

LA = ZoneInfo("America/Los_Angeles")
ZONES = [
    "America/Los_Angeles",
    "America/New_York",
    "Europe/London",
    "Europe/Berlin",
    "Australia/Sydney",
    "Asia/Kolkata",
    "Pacific/Chatham",
    "UTC",
]


def test_spring_forward_gap_moves_to_first_valid_minute() -> None:
    # 2027-03-14 02:00 -> 03:00 in Los Angeles: 02:30 doesn't exist.
    at = sl.to_utc(date(2027, 3, 14), time(2, 30), LA)
    assert at == datetime(2027, 3, 14, 10, 0, tzinfo=UTC)  # 03:00 PDT
    assert at.astimezone(LA).strftime("%H:%M") == "03:00"


def test_fall_back_ambiguous_time_uses_first_occurrence() -> None:
    # 2027-11-07 01:00-02:00 happens twice; the first one is PDT (UTC-7).
    at = sl.to_utc(date(2027, 11, 7), time(1, 30), LA)
    assert at == datetime(2027, 11, 7, 8, 30, tzinfo=UTC)


def test_dst_days_have_23_and_25_hours() -> None:
    lo, hi = sl.day_bounds(date(2027, 3, 14), LA)
    assert hi - lo == timedelta(hours=23)
    lo, hi = sl.day_bounds(date(2027, 11, 7), LA)
    assert hi - lo == timedelta(hours=25)


def test_template_keeps_wall_clock_across_dst() -> None:
    start = datetime(2027, 3, 8, 8, tzinfo=UTC)  # Monday before the change
    slots = list(sl.iter_slots(sl.default_template(), LA, start, start + timedelta(days=14)))
    per_day = Counter(s.local_day for s in slots)
    assert set(per_day.values()) == {3}  # 3 a day, every day, both weeks
    for s in slots:
        assert s.at.astimezone(LA).strftime("%H:%M") == s.local_time
        expected = sl.WEEKEND_TIMES if s.local_day.weekday() >= 5 else sl.WEEKDAY_TIMES
        assert s.local_time in expected


def test_offsets_shift_every_slot() -> None:
    start = datetime(2027, 6, 7, 7, tzinfo=UTC)
    base = list(sl.iter_slots([(0, "07:30")], LA, start, start + timedelta(days=7)))
    off = list(sl.iter_slots([(0, "07:30")], LA, start, start + timedelta(days=7), 30))
    assert [b.at + timedelta(minutes=30) for b in base] == [o.at for o in off]


@settings(max_examples=300, deadline=None)
@given(
    zone=st.sampled_from(ZONES),
    day=st.dates(min_value=date(2026, 1, 1), max_value=date(2030, 12, 31)),
    hh=st.integers(0, 23),
    mm=st.integers(0, 59),
)
def test_to_utc_lands_on_or_just_after_the_wall_time(
    zone: str, day: date, hh: int, mm: int
) -> None:
    tz = ZoneInfo(zone)
    at = sl.to_utc(day, time(hh, mm), tz)
    local = at.astimezone(tz)
    wanted = datetime.combine(day, time(hh, mm))
    got = local.replace(tzinfo=None)
    assert wanted <= got < wanted + timedelta(hours=2)  # equal, or pushed past a DST gap
    if got != wanted:  # only possible inside a gap: the minute before `got` doesn't exist
        assert local.utcoffset() != (local - timedelta(hours=3)).utcoffset()


@settings(max_examples=200, deadline=None)
@given(
    zone=st.sampled_from(ZONES),
    start_day=st.dates(min_value=date(2026, 1, 1), max_value=date(2030, 12, 1)),
    days=st.integers(1, 40),
    offset=st.integers(-60, 120),
)
def test_iter_slots_is_sorted_unique_and_in_range(
    zone: str, start_day: date, days: int, offset: int
) -> None:
    tz = ZoneInfo(zone)
    start = datetime.combine(start_day, time(0), tzinfo=UTC)
    end = start + timedelta(days=days)
    out = [s.at for s in sl.iter_slots(sl.default_template(), tz, start, end, offset)]
    assert out == sorted(out) and len(out) == len(set(out))
    assert all(start <= x < end for x in out)
    assert abs(len(out) - 3 * days) <= 6  # 3 a day, give or take the partial edge days


@settings(max_examples=200, deadline=None)
@given(
    n=st.integers(0, 60),
    hours=st.integers(1, 24 * 14),
    gap=st.integers(0, 600),
)
def test_spread_respects_range_and_gap(n: int, hours: int, gap: int) -> None:
    start = datetime(2027, 1, 1, tzinfo=UTC)
    end = start + timedelta(hours=hours)
    out = sl.spread(start, end, n, timedelta(minutes=gap))
    assert len(out) <= n
    assert all(start <= x < end for x in out)
    diffs = [b - a for a, b in itertools.pairwise(out)]
    assert all(d >= timedelta(minutes=gap) - timedelta(seconds=1) for d in diffs)


def test_youtube_quota_window_is_the_pacific_day() -> None:
    w = quotas.window("youtube", datetime(2027, 3, 14, 12, tzinfo=UTC))  # DST day
    assert w.start == datetime(2027, 3, 14, 8, tzinfo=UTC)
    assert w.end == datetime(2027, 3, 15, 7, tzinfo=UTC)
