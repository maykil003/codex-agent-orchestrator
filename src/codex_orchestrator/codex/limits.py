"""Usage-limit awareness for Codex API calls.

Codex enforces rate limits on its own quota (tokens/minute, requests/minute).
When the SDK surfaces them we must back off *without* hammering, and without
inventing a parallel quota system of our own. This module:

* extracts a retry-after hint from common error shapes (headers-like text,
  ``retry_after`` attributes, JSON payloads),
* wraps an operation in the shared retry policy, honouring that hint.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from typing import Any, TypeVar

from ..resilience.retry import RetryPolicy, retry_call

T = TypeVar("T")

_RETRY_AFTER_SECONDS = re.compile(r"retry[-_ ]?after[^\d]{0,12}(\d+(?:\.\d+)?)", re.IGNORECASE)
_RATE_LIMIT_HINTS = ("rate limit", "too many requests", "429", "quota exceeded", "slow down")


def extract_retry_after_seconds(error: BaseException) -> float | None:
    """Best-effort retry-after extraction from an exception's text/attributes."""
    for candidate in (
        getattr(error, "retry_after", None),
        getattr(error, "retry_after_seconds", None),
        getattr(error, "response", None) and getattr(error.response, "headers", {}).get("retry-after"),
    ):
        if isinstance(candidate, (int, float)) and candidate >= 0:
            return float(candidate)
        if isinstance(candidate, str) and candidate.strip().isdigit():
            return float(candidate.strip())
    for text in (str(error), repr(error)):
        match = _RETRY_AFTER_SECONDS.search(text)
        if match:
            return float(match.group(1))
    body = getattr(error, "body", None)
    if isinstance(body, dict):
        nested = body.get("retry_after") or body.get("retryAfter")
        if isinstance(nested, (int, float)):
            return float(nested)
    return None


def looks_like_rate_limit(error: BaseException) -> bool:
    lowered = str(error).lower()
    return any(hint in lowered for hint in _RATE_LIMIT_HINTS)


class UsageLimitGuard:
    """Runs SDK calls with backoff, respecting Codex's own retry hints."""

    def __init__(self, policy: RetryPolicy, logger=None) -> None:
        self._policy = policy
        self._logger = logger

    def run(self, operation: Callable[[], T], *, on_retry: Callable[[int, BaseException, float], None] | None = None) -> T:
        def default_on_retry(attempt: int, exc: BaseException, delay: float) -> None:
            hint = extract_retry_after_seconds(exc)
            if hint is not None and hint > delay:
                delay = hint
            if self._logger is not None:
                self._logger.warning("codex call failed (attempt %s): %s; retrying in %.1fs", attempt, exc, delay)
            if on_retry is not None:
                on_retry(attempt, exc, delay)

        return retry_call(operation, self._policy, on_retry=default_on_retry)


def parse_json_error_body(payload: str) -> dict[str, Any]:
    """Decode a JSON error body, tolerating non-JSON text."""
    try:
        decoded = json.loads(payload)
        return decoded if isinstance(decoded, dict) else {}
    except (ValueError, TypeError):
        return {}