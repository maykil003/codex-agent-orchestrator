"""UTC time helpers. Everything persisted is aware ISO-8601 in UTC."""

from __future__ import annotations

from datetime import UTC, datetime

UTC = UTC


def utcnow() -> datetime:
    """Current time as an aware UTC datetime."""
    return datetime.now(UTC)


def to_iso(value: datetime) -> str:
    """Serialize an aware datetime to a stable ISO-8601 UTC string."""
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).isoformat(timespec="milliseconds")


def from_iso(value: str) -> datetime:
    """Parse an ISO-8601 string produced by :func:`to_iso` back to aware UTC."""
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def iso_window_start(value: datetime) -> str:
    """ISO string for the start of the clock hour containing value."""
    return to_iso(value.replace(minute=0, second=0, microsecond=0))


def epoch_seconds(value: datetime) -> float:
    """POSIX timestamp for an aware datetime."""
    return value.timestamp()