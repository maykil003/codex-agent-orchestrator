"""Resource quotas: concurrency, token budgets, and task-rate limits.

The quota manager answers one question — *may this task start right now?* —
from durable data, so the same answer holds in every worker process. Token
usage is summed from finished runs, so a restart mid-window cannot game it.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

from .config import QuotaConfig
from .errors import QuotaExceededError
from .timeutil import to_iso, utcnow

HOUR_SECONDS = 3600


@dataclass(frozen=True)
class QuotaDecision:
    allowed: bool
    reason: str = ""
    retry_after_seconds: float = 0.0

    @classmethod
    def yes(cls) -> QuotaDecision:
        return cls(True)

    @classmethod
    def no(cls, reason: str, retry_after_seconds: float = 0.0) -> QuotaDecision:
        return cls(False, reason, retry_after_seconds)


class QuotaManager:
    """Decides whether the next task may start under the configured quotas."""

    def __init__(self, store, config: QuotaConfig) -> None:
        self._store = store
        self._config = config

    def can_start(self) -> QuotaDecision:
        if self._store.active_run_count() >= self._config.max_concurrent_tasks:
            return QuotaDecision.no(
                f"max_concurrent_tasks={self._config.max_concurrent_tasks} reached",
                retry_after_seconds=5.0,
            )
        window_start = to_iso(utcnow() - timedelta(seconds=HOUR_SECONDS))
        usage = self._store.usage_since(window_start)
        if self._config.max_tokens_per_hour and usage["total_tokens"] >= self._config.max_tokens_per_hour:
            return QuotaDecision.no(
                f"max_tokens_per_hour={self._config.max_tokens_per_hour} reached"
                f" ({usage['total_tokens']} used)",
                retry_after_seconds=60.0,
            )
        if self._config.max_tasks_per_hour:
            succeeded = self._store.succeeded_runs_since(window_start)
            if succeeded >= self._config.max_tasks_per_hour:
                return QuotaDecision.no(
                    f"max_tasks_per_hour={self._config.max_tasks_per_hour} reached ({succeeded} done)",
                    retry_after_seconds=60.0,
                )
        return QuotaDecision.yes()

    def require(self) -> None:
        decision = self.can_start()
        if not decision.allowed:
            raise QuotaExceededError(decision.reason)

    def snapshot(self) -> dict[str, int]:
        """Current window usage for the dashboard and ``status``."""
        window_start = to_iso(utcnow() - timedelta(seconds=HOUR_SECONDS))
        usage = self._store.usage_since(window_start)
        return {
            "active_runs": self._store.active_run_count(),
            "max_concurrent_tasks": self._config.max_concurrent_tasks,
            "tokens_last_hour": usage["total_tokens"],
            "max_tokens_per_hour": self._config.max_tokens_per_hour,
            "succeeded_last_hour": self._store.succeeded_runs_since(window_start),
            "max_tasks_per_hour": self._config.max_tasks_per_hour,
        }