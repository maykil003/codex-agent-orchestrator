"""A small, dependency-free cron parser (standard 5-field syntax).

Supported per field: ``*``, ``*/step``, lists (``1,5,7``), ranges (``1-5``),
ranges with step (``1-30/2``), and three-letter month / day names
(``JAN``, ``MON``). Day-of-week ``0`` and ``7`` both mean Sunday.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from .errors import ValidationError

_MONTH_NAMES = {
    "JAN": 1, "FEB": 2, "MAR": 3, "APR": 4, "MAY": 5, "JUN": 6,
    "JUL": 7, "AUG": 8, "SEP": 9, "OCT": 10, "NOV": 11, "DEC": 12,
}
_DOW_NAMES = {"SUN": 0, "MON": 1, "TUE": 2, "WED": 3, "THU": 4, "FRI": 5, "SAT": 6}

_FIELD_SPECS = (
    ("minute", 0, 59, None),
    ("hour", 0, 23, None),
    ("day of month", 1, 31, None),
    ("month", 1, 12, _MONTH_NAMES),
    ("day of week", 0, 6, _DOW_NAMES),
)

_MAX_SEARCH_DAYS = 366 * 4


@dataclass(frozen=True)
class CronSchedule:
    """A parsed cron expression: ``minute hour day-of-month month day-of-week``."""

    expression: str
    minutes: frozenset[int]
    hours: frozenset[int]
    days: frozenset[int]
    months: frozenset[int]
    dows: frozenset[int]

    def matches(self, value: datetime) -> bool:
        moment = value.astimezone(UTC)
        dow = (moment.weekday() + 1) % 7  # python Monday=0 -> cron Sunday=0
        return (
            moment.minute in self.minutes
            and moment.hour in self.hours
            and moment.day in self.days
            and moment.month in self.months
            and dow in self.dows
        )

    def next_after(self, value: datetime) -> datetime | None:
        """Next matching moment strictly after ``value`` (UTC, minute precision)."""
        moment = value.astimezone(UTC).replace(second=0, microsecond=0) + timedelta(minutes=1)
        horizon = moment + timedelta(days=_MAX_SEARCH_DAYS)
        while moment < horizon:
            if moment.month not in self.months:
                # Jump to the first minute of the next month.
                month = moment.month + 1
                year = moment.year + (1 if month > 12 else 0)
                moment = moment.replace(year=year, month=month if month <= 12 else 1, day=1, hour=0, minute=0)
                continue
            if moment.day not in self.days or ((moment.weekday() + 1) % 7) not in self.dows:
                moment = (moment + timedelta(days=1)).replace(hour=0, minute=0)
                continue
            if moment.hour not in self.hours or moment.minute not in self.minutes:
                moment = moment + timedelta(minutes=1)
                if moment.hour == 0 and moment.minute == 0:
                    continue  # day rolled over; re-check day/month
                continue
            return moment
        return None

    def iter_after(self, value: datetime, count: int) -> Iterator[datetime]:
        current = value
        for _ in range(count):
            nxt = self.next_after(current)
            if nxt is None:
                return
            yield nxt
            current = nxt


def _parse_field(raw: str, name: str, low: int, high: int, names: dict[str, int] | None) -> frozenset[int]:
    raw = raw.strip()
    if not raw:
        raise ValidationError(f"cron {name} field is empty")
    values: set[int] = set()
    for part in raw.split(","):
        part = part.strip().upper()
        if not part:
            raise ValidationError(f"cron {name} field has an empty element: {raw!r}")
        step = 1
        if "/" in part:
            base, _, step_text = part.partition("/")
            if not step_text.isdigit() or int(step_text) < 1:
                raise ValidationError(f"cron {name} step must be a positive integer: {part!r}")
            step = int(step_text)
            part = base
        if part == "*":
            start, end = low, high
        elif "-" in part:
            start_text, _, end_text = part.partition("-")
            start = _parse_value(start_text, name, low, high, names)
            end = _parse_value(end_text, name, low, high, names)
            if start > end:
                raise ValidationError(f"cron {name} range is inverted: {part!r}")
        else:
            start = end = _parse_value(part, name, low, high, names)
        values.update(range(start, end + 1, step))
    if name == "day of week":
        values = {0 if value == 7 else value for value in values}
    return frozenset(values)


def _parse_value(text: str, name: str, low: int, high: int, names: dict[str, int] | None) -> int:
    text = text.strip().upper()
    if names and text in names:
        return names[text]
    if not text.isdigit():
        raise ValidationError(f"cron {name} value must be an integer or name: {text!r}")
    value = int(text)
    if value == 7 and name == "day of week":
        return 7
    if not low <= value <= high:
        raise ValidationError(f"cron {name} value out of range {low}-{high}: {value}")
    return value


def parse_cron(expression: str) -> CronSchedule:
    """Parse a 5-field cron expression, raising :class:`ValidationError` if bad."""
    if not isinstance(expression, str):
        raise ValidationError("cron expression must be a string")
    fields = expression.split()
    if len(fields) != 5:
        raise ValidationError(
            f"cron expression needs exactly 5 fields (minute hour day-of-month month day-of-week), got {len(fields)}"
        )
    parsed = [
        _parse_field(field, name, low, high, names)
        for field, (name, low, high, names) in zip(fields, _FIELD_SPECS, strict=True)
    ]
    names = ("minutes", "hours", "days", "months", "dows")
    return CronSchedule(
        expression=expression,
        **dict(zip(names, parsed, strict=True)),
    )