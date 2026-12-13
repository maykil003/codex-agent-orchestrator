"""Retry policy: exponential backoff with full jitter and error classification.

Between-attempt delays are persisted (``tasks.scheduled_for``), so a delay set
by one process is honoured after a restart by another.
"""

from __future__ import annotations

import random
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import timedelta
from typing import TypeVar

from ..errors import (
    CancelledError,
    CodexError,
    ConfigError,
    OrchestratorError,
    ValidationError,
)
from ..timeutil import from_iso, to_iso, utcnow

T = TypeVar("T")

#: Errors worth retrying: transient infrastructure problems. A validation or
#: configuration error will fail identically forever.
#: Transient infrastructure problems worth retrying.
_RETRYABLE: tuple[type[BaseException], ...] = (
    ConnectionError,
    TimeoutError,
    CodexError,
)
#: Permanent problems: retrying reproduces the same failure forever.
_NON_RETRYABLE: tuple[type[BaseException], ...] = (
    CancelledError,
    ConfigError,
    ValidationError,
)


@dataclass(frozen=True)
class RetryPolicy:
    max_attempts: int = 5
    base_delay: float = 2.0
    max_delay: float = 300.0
    jitter: float = 0.2

    def delay_for(self, attempt: int) -> float:
        """Backoff delay in seconds *after* the given failed attempt (1-based).

        ``delay = min(base * 2**(attempt-1), max_delay)`` then scaled by
        ``1 ± jitter`` so concurrent workers do not thunder together.
        """
        if attempt < 1:
            raise ValueError("attempt is 1-based")
        raw = min(self.base_delay * (2 ** (attempt - 1)), self.max_delay)
        if self.jitter:
            scale = random.uniform(1.0 - self.jitter, 1.0 + self.jitter)
            raw *= scale
        return max(raw, 0.0)

    def should_retry(self, attempt: int, error: BaseException | None) -> bool:
        if attempt >= self.max_attempts:
            return False
        return error is None or is_retryable(error)

    def next_run_at(self, attempt: int) -> str:
        """ISO timestamp for the retry following ``attempt``."""
        return to_iso(utcnow() + timedelta(seconds=self.delay_for(attempt)))


def is_retryable(error: BaseException) -> bool:
    """Classify: unknown errors retry, known-permanent errors do not."""
    if isinstance(error, _NON_RETRYABLE):
        return False
    return isinstance(error, (*_RETRYABLE, OrchestratorError))


def retry_call(
    operation: Callable[[], T],
    policy: RetryPolicy,
    *,
    on_retry: Callable[[int, BaseException, float], None] | None = None,
    sleep: Callable[[float], None] | None = None,
    give_up: Iterable[type[BaseException]] | None = None,
) -> T:
    """Run ``operation`` until it succeeds or the policy says stop.

    Used for in-run transient failures (Codex rate limits, socket hiccups).
    Per-attempt scheduling across restarts lives in the runner instead.
    """
    from time import sleep as _default_sleep

    sleep = sleep or _default_sleep
    permanent = tuple(give_up or ())
    attempt = 0
    while True:
        attempt += 1
        try:
            return operation()
        except BaseException as exc:
            if isinstance(exc, permanent) or not policy.should_retry(attempt, exc):
                raise
            delay = policy.delay_for(attempt)
            if on_retry is not None:
                on_retry(attempt, exc, delay)
            sleep(delay)


def seconds_until(iso_timestamp: str) -> float:
    """Non-negative seconds until ``iso_timestamp`` (0 when in the past)."""
    delta = (from_iso(iso_timestamp) - utcnow()).total_seconds()
    return max(delta, 0.0)