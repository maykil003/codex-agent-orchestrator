"""Cron parsing and next-run computation."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from codex_orchestrator.cron_parse import parse_cron
from codex_orchestrator.errors import ValidationError


def utc(*args: int) -> datetime:
    return datetime(*args, tzinfo=UTC)


@pytest.mark.parametrize(
    "expression",
    ["0 0 * * *", "*/15 * * * *", "0 9 * * 1", "0 0 1 1 *", "30 2 29 2 *",
     "0 0 * JAN MON", "1-30/2 * * * *", "0 0 * * 0", "0 0 * * 7", "0 0-23/2 * * *"],
)
def test_valid_expressions_parse(expression: str) -> None:
    schedule = parse_cron(expression)
    assert schedule.expression == expression


@pytest.mark.parametrize(
    "expression",
    ["", "*", "* * * *", "* * * * * *", "60 * * * *", "* 24 * * *", "* * 0 * *",
     "* * * 13 *", "* * * * 8", "5-1 * * * *", "*/0 * * * *", "a * * * *", "*/-2 * * * *"],
)
def test_invalid_expressions_raise(expression: str) -> None:
    with pytest.raises(ValidationError):
        parse_cron(expression)


def test_every_fifteen_minutes() -> None:
    schedule = parse_cron("*/15 * * * *")
    assert schedule.next_after(utc(2026, 12, 13, 10, 3)) == utc(2026, 12, 13, 10, 15)
    assert schedule.next_after(utc(2026, 12, 13, 10, 45)) == utc(2026, 12, 13, 11, 0)
    assert schedule.next_after(utc(2026, 12, 13, 23, 50)) == utc(2026, 12, 14, 0, 0)


def test_weekly_monday_9am() -> None:
    schedule = parse_cron("0 9 * * 1")
    # 2026-12-13 is a Sunday; next Monday is the 14th.
    assert schedule.next_after(utc(2026, 12, 13, 8, 0)) == utc(2026, 12, 14, 9, 0)
    assert schedule.next_after(utc(2026, 12, 14, 9, 0)) == utc(2026, 12, 21, 9, 0)


def test_monthly_first_of_year() -> None:
    schedule = parse_cron("0 0 1 1 *")
    assert schedule.next_after(utc(2026, 6, 15)) == utc(2027, 1, 1, 0, 0)


def test_leap_day() -> None:
    schedule = parse_cron("30 2 29 2 *")
    assert schedule.next_after(utc(2026, 1, 1)) == utc(2028, 2, 29, 2, 30)


def test_named_fields() -> None:
    schedule = parse_cron("0 0 * JAN MON")
    assert schedule.next_after(utc(2026, 2, 2)) == utc(2027, 1, 4, 0, 0)


def test_step_range() -> None:
    # Odd minutes: 1, 3, 5, ..., 29.
    schedule = parse_cron("1-30/2 * * * *")
    assert schedule.next_after(utc(2026, 12, 13, 0, 30)) == utc(2026, 12, 13, 1, 1)
    assert schedule.next_after(utc(2026, 12, 13, 1, 5)) == utc(2026, 12, 13, 1, 7)


def test_sunday_zero_and_seven_match() -> None:
    assert parse_cron("0 0 * * 0").matches(utc(2026, 12, 13, 0, 0))
    assert parse_cron("0 0 * * 7").matches(utc(2026, 12, 13, 0, 0))
    assert not parse_cron("0 0 * * 1").matches(utc(2026, 12, 13, 0, 0))


def test_matches_uses_minute_precision() -> None:
    schedule = parse_cron("30 2 * * *")
    assert schedule.matches(utc(2026, 12, 13, 2, 30))
    assert not schedule.matches(utc(2026, 12, 13, 2, 31))


def test_iter_after_yields_sequence() -> None:
    schedule = parse_cron("0 12 * * *")
    days = list(schedule.iter_after(utc(2026, 12, 13, 0, 0), 3))
    assert days == [utc(2026, 12, 13, 12, 0), utc(2026, 12, 14, 12, 0), utc(2026, 12, 15, 12, 0)]


def test_impossible_expression_returns_none() -> None:
    schedule = parse_cron("0 0 30 2 *")  # February 30th never happens
    assert schedule.next_after(utc(2026, 1, 1)) is None