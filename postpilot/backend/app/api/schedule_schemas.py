"""Schemas for queues, scheduling, calendar and coverage (stage 3)."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, Field

from app.db.models import Queue, SocialAccount
from app.services import scheduling


class SlotIn(BaseModel):
    weekday: int = Field(ge=0, le=6, description="Monday=0 .. Sunday=6")
    time: str = Field(pattern=r"^\d{1,2}:\d{2}$")


class QueueIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    timezone: str | None = None
    offsets: dict[str, int] = Field(default_factory=dict)
    slots: list[SlotIn] | None = None  # default: 3 a day
    account_ids: list[uuid.UUID] = Field(default_factory=list)


class QueuePatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    timezone: str | None = None
    paused: bool | None = None
    offsets: dict[str, int] | None = None
    slots: list[SlotIn] | None = None
    account_ids: list[uuid.UUID] | None = None


class QueueAccount(BaseModel):
    id: uuid.UUID
    platform: str
    handle: str
    offset_minutes: int


class QueueOut(BaseModel):
    id: uuid.UUID
    name: str
    timezone: str
    paused: bool
    is_default: bool
    offsets: dict[str, int]
    slots: list[SlotIn]
    accounts: list[QueueAccount]
    items: int

    @classmethod
    def of(cls, q: Queue, tz: str, accts: list[SocialAccount], items: int) -> QueueOut:
        return cls(
            id=q.id,
            name=q.name,
            timezone=tz,
            paused=q.paused,
            is_default=q.is_default,
            offsets=q.offsets or {},
            slots=[SlotIn(weekday=s.weekday, time=s.local_time) for s in q.slots],
            accounts=[
                QueueAccount(
                    id=a.id,
                    platform=a.platform,
                    handle=a.handle,
                    offset_minutes=scheduling.offset_for(q, a),
                )
                for a in accts
            ],
            items=items,
        )


class QueueItemOut(BaseModel):
    post_id: uuid.UUID
    position: float
    label: str
    kind: str
    next_at: datetime | None
    states: dict[str, str]


class ReorderIn(BaseModel):
    post_ids: list[uuid.UUID] = Field(min_length=1)


class ScheduleIn(BaseModel):
    post_ids: list[uuid.UUID] = Field(min_length=1, max_length=1000)
    mode: Literal["queue", "at", "spread"] = "queue"
    queue: str | None = None  # id or name; default queue if empty
    account_ids: list[uuid.UUID] | None = None  # default: the queue's accounts (queue mode)
    at: datetime | None = None
    start: datetime | None = None
    end: datetime | None = None
    min_gap_minutes: int = Field(default=60, ge=0, le=7 * 24 * 60)
    preview: bool = False


class AssignmentOut(BaseModel):
    post_id: uuid.UUID
    account_id: uuid.UUID
    platform: str
    at: datetime


class SkipOut(BaseModel):
    post: str
    account: str
    why: str


class ScheduleOut(BaseModel):
    preview: bool
    mode: str
    batch_id: str | None = None
    assignments: list[AssignmentOut]
    skipped: list[SkipOut]
    warnings: list[str]


class ReschedulePatch(BaseModel):
    scheduled_at: datetime


class DayCountOut(BaseModel):
    account_id: uuid.UUID
    platform: str
    handle: str
    day: date
    planned: int
    published: int
    minimum: int
    short: int


class CalendarItem(BaseModel):
    id: uuid.UUID
    post_id: uuid.UUID
    account_id: uuid.UUID
    platform: str
    handle: str
    at: datetime
    state: str
    label: str
    kind: str
    dry_run: bool
    url: str | None
    etag: str
    queued: bool


class CalendarOut(BaseModel):
    timezone: str
    items: list[CalendarItem]
    days: list[DayCountOut]


class RunwayOut(BaseModel):
    account_id: uuid.UUID
    platform: str
    handle: str
    scheduled: int
    backlog: int
    evergreen: int = 0
    days: float
