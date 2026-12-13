"""Retry policy: exponential backoff, jitter bounds, error classification."""

from __future__ import annotations

from datetime import timedelta

import pytest

from codex_orchestrator.errors import CancelledError, ConfigError, ExecutorError
from codex_orchestrator.resilience.retry import (
    RetryPolicy,
    is_retryable,
    retry_call,
    seconds_until,
)
from codex_orchestrator.timeutil import from_iso, to_iso, utcnow


def test_delay_doubles_and_caps() -> None:
    policy = RetryPolicy(base_delay=1.0, max_delay=8.0, jitter=0.0)
    assert policy.delay_for(1) == 1.0
    assert policy.delay_for(2) == 2.0
    assert policy.delay_for(3) == 4.0
    assert policy.delay_for(4) == 8.0
    assert policy.delay_for(10) == 8.0
    with pytest.raises(ValueError):
        policy.delay_for(0)


def test_jitter_stays_within_bounds() -> None:
    policy = RetryPolicy(base_delay=4.0, max_delay=100.0, jitter=0.25)
    for attempt in range(1, 4):
        delay = policy.delay_for(attempt)
        base = min(4.0 * 2 ** (attempt - 1), 100.0)
        assert base * 0.75 <= delay <= base * 1.25


def test_should_retry_stops_at_max_attempts() -> None:
    policy = RetryPolicy(max_attempts=3)
    assert policy.should_retry(1, ExecutorError("x"))
    assert policy.should_retry(2, ExecutorError("x"))
    assert not policy.should_retry(3, ExecutorError("x"))
    assert not policy.should_retry(1, ConfigError("bad setup"))


@pytest.mark.parametrize(
    "error, expected",
    [
        (ExecutorError("transient"), True),
        (ConnectionResetError("socket"), True),
        (TimeoutError("slow"), True),
        (CancelledError("stop"), False),
        (ConfigError("no"), False),
    ],
)
def test_error_classification(error, expected) -> None:
    assert is_retryable(error) is expected


def test_next_run_at_advances_by_the_backoff_delay() -> None:
    policy = RetryPolicy(base_delay=10.0, max_delay=100.0, jitter=0.0)
    stamp = policy.next_run_at(2)
    delta = from_iso(stamp) - utcnow()
    assert timedelta(seconds=19) < delta < timedelta(seconds=21)


def test_retry_call_retries_then_succeeds() -> None:
    policy = RetryPolicy(max_attempts=5, base_delay=0.0, jitter=0.0)
    slept: list[float] = []
    calls: list[int] = []

    def flaky() -> str:
        calls.append(1)
        if len(calls) < 3:
            raise ConnectionError("nope")
        return "ok"

    assert retry_call(flaky, policy, sleep=slept.append) == "ok"
    assert len(calls) == 3
    assert slept == [0.0, 0.0]


def test_retry_call_gives_up_on_permanent_errors() -> None:
    policy = RetryPolicy(max_attempts=5, base_delay=0.0, jitter=0.0)
    calls: list[int] = []

    def broken() -> str:
        calls.append(1)
        raise CancelledError("stop")

    with pytest.raises(CancelledError):
        retry_call(broken, policy, sleep=lambda _s: None)
    assert len(calls) == 1


def test_seconds_until_clamps_to_zero() -> None:
    assert seconds_until(to_iso(utcnow())) == 0.0
    future = to_iso(utcnow().replace(microsecond=0))
    assert seconds_until(future) >= 0.0