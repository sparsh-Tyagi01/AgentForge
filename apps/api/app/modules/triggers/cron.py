"""Five-field cron evaluated as local calendar time, with explicit UTC fold rules."""

import re
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Literal
from zoneinfo import ZoneInfo

DSTPolicy = Literal["SKIP", "FIRST", "SECOND", "BOTH"]
MisfirePolicy = Literal["SKIP", "CATCH_UP"]
Field = tuple[int, ...]
PART = re.compile(r"(\*|[0-9]{1,2})(?:-([0-9]{1,2}))?(?:/([0-9]{1,2}))?", re.ASCII)


def field(token: str, low: int, high: int) -> Field:
    values: set[int] = set()
    for piece in token.split(","):
        match = PART.fullmatch(piece)
        if match is None:
            raise ValueError("Invalid cron field")
        start, end, step = match.groups()
        if start == "*":
            if end is not None:
                raise ValueError("Invalid cron range")
            first, last = low, high
        else:
            first = int(start)
            last = int(end) if end is not None else high if step is not None else first
        stride = int(step) if step is not None else 1
        if not low <= first <= last <= high or not 1 <= stride <= high - low + 1:
            raise ValueError("Cron field out of bounds")
        values.update(range(first, last + 1, stride))
    return tuple(sorted(values))


@dataclass(frozen=True)
class Cron:
    minutes: Field
    hours: Field
    days: Field
    months: Field
    weekdays: Field
    any_day: bool
    any_weekday: bool

    @classmethod
    def parse(cls, expression: str) -> "Cron":
        parts = expression.split()
        if len(parts) != 5 or len(expression) > 200 or not expression.isascii():
            raise ValueError("Expected five numeric cron fields")
        minute, hour, day, month, weekday = parts
        return cls(
            field(minute, 0, 59),
            field(hour, 0, 23),
            field(day, 1, 31),
            field(month, 1, 12),
            tuple(sorted({value % 7 for value in field(weekday, 0, 7)})),
            day.startswith("*"),
            weekday.startswith("*"),
        )

    def matches(self, day: date) -> bool:
        if day.month not in self.months:
            return False
        dom = day.day in self.days
        dow = (day.weekday() + 1) % 7 in self.weekdays
        # Vixie cron semantics: restricted day fields are ORed.
        return (dom and dow) if self.any_day or self.any_weekday else (dom or dow)

    def next(self, after: datetime, zone: ZoneInfo, policy: DSTPolicy) -> datetime:
        if after.tzinfo is None:
            raise ValueError("A timezone-aware instant is required")
        after = after.astimezone(UTC)
        first = after.astimezone(zone).date()
        for offset in range(366 * 8 + 2):
            day = first + timedelta(days=offset)
            if not self.matches(day):
                continue
            due = min(
                (
                    instant
                    for hour in self.hours
                    for minute in self.minutes
                    for instant in utc_candidates(
                        datetime.combine(day, time(hour, minute)), zone, policy
                    )
                    if instant > after
                ),
                default=None,
            )
            if due is not None:
                return due
        raise ValueError("Schedule has no occurrence in the next eight years")


def utc_candidates(wall: datetime, zone: ZoneInfo, policy: DSTPolicy) -> tuple[datetime, ...]:
    instants = sorted(
        {
            instant
            for fold in (0, 1)
            if (instant := wall.replace(tzinfo=zone, fold=fold).astimezone(UTC))
            .astimezone(zone)
            .replace(tzinfo=None)
            == wall
        }
    )
    if len(instants) < 2 or policy == "BOTH":
        return tuple(instants)
    if policy == "SKIP":
        return ()
    return (instants[0 if policy == "FIRST" else 1],)
