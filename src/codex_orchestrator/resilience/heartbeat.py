"""Heartbeat and staleness detection.

Every live run carries a ``heartbeat_at`` stamp refreshed by its worker and by
this monitor's background tick. A run whose stamp falls behind
``stale_run_seconds`` is treated as dead: interrupted here, requeued by
:mod:`codex_orchestrator.resilience.recovery`.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from datetime import timedelta

from ..models import RunStatus
from ..timeutil import to_iso, utcnow

StaleHandler = Callable[[str, str], None]  # (run_id, task_id) -> None


class HeartbeatMonitor:
    """Refreshes heartbeat stamps and flags dead runs."""

    def __init__(
        self,
        store,
        *,
        interval_seconds: float = 5.0,
        stale_after_seconds: float = 120.0,
        on_stale: StaleHandler | None = None,
    ) -> None:
        self._store = store
        self._interval = max(interval_seconds, 0.1)
        self._stale_after = max(stale_after_seconds, 1.0)
        self._on_stale = on_stale
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def beat(self, run_id: str) -> None:
        """Called by the worker while a task is executing."""
        self._store.update_run(run_id, heartbeat_at=to_iso(utcnow()))

    def beat_all(self) -> None:
        """Refresh every running run in one statement (monitor tick)."""
        with self._store._transaction() as conn:
            conn.execute(
                "UPDATE runs SET heartbeat_at = ? WHERE status = ?",
                (to_iso(utcnow()), RunStatus.RUNNING.value),
            )

    def detect_stale(self) -> list[tuple[str, str]]:
        """Mark stale runs interrupted; return their (run_id, task_id) pairs."""
        cutoff = to_iso(utcnow() - timedelta(seconds=self._stale_after))
        stale = self._store.stale_runs(cutoff)
        results: list[tuple[str, str]] = []
        for run in stale:
            self._store.finish_run(run.id, status=RunStatus.INTERRUPTED.value, error="heartbeat stale")
            results.append((run.id, run.task_id))
            if self._on_stale is not None:
                self._on_stale(run.id, run.task_id)
        return results

    def _loop(self) -> None:
        while not self._stop.wait(self._interval):
            try:
                self.beat_all()
                self.detect_stale()
            except Exception:  # the monitor must survive store hiccups
                continue

    def start(self) -> None:
        if self._thread is not None:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="heartbeat", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=self._interval + 1.0)
            self._thread = None