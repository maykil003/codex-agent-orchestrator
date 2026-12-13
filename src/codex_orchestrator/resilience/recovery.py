"""Crash recovery: reconcile durable state into a consistent, resumable shape.

Runs once at startup and periodically afterwards. Every step is idempotent, so
running recovery twice in a row changes nothing the second time. It never
discards completed work: succeeded runs and their checkpoints are kept, which
is what lets a restarted worker resume a Codex thread instead of redoing it.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

from ..models import AgentStatus, RunStatus, TaskStatus
from ..timeutil import to_iso, utcnow


@dataclass
class RecoveryReport:
    runs_interrupted: list[str] = field(default_factory=list)
    tasks_requeued: list[str] = field(default_factory=list)
    tasks_failed: list[str] = field(default_factory=list)
    agents_offline: list[str] = field(default_factory=list)
    schedules_recomputed: list[str] = field(default_factory=list)

    @property
    def changed(self) -> bool:
        return bool(
            self.runs_interrupted
            or self.tasks_requeued
            or self.tasks_failed
            or self.agents_offline
            or self.schedules_recomputed
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "runs_interrupted": self.runs_interrupted,
            "tasks_requeued": self.tasks_requeued,
            "tasks_failed": self.tasks_failed,
            "agents_offline": self.agents_offline,
            "schedules_recomputed": self.schedules_recomputed,
        }


class RecoveryManager:
    """Reconciles the store after crashes, kills, or power loss."""

    def __init__(self, store, *, retry_policy, event_bus=None, logger=None) -> None:
        self._store = store
        self._policy = retry_policy
        self._events = event_bus
        self._logger = logger

    # ---------------------------------------------------------------- helpers

    def _emit(self, type: str, entity: str, entity_id: str, payload: dict) -> None:
        if self._events is not None:
            self._events.publish(type, entity, entity_id=entity_id, level="warning", payload=payload)

    def _requeue(self, task_id: str, attempt: int, reason: str) -> str:
        """Pending with a persisted backoff, or failed when attempts ran out."""
        if attempt < self._policy.max_attempts:
            self._store.update_task(
                task_id,
                status=TaskStatus.PENDING.value,
                last_error=reason,
                scheduled_for=self._policy.next_run_at(attempt),
            )
            return "requeued"
        self._store.update_task(task_id, status=TaskStatus.FAILED.value, last_error=reason)
        return "failed"

    # ------------------------------------------------------------------ steps

    def interrupt_stale_runs(self, stale_after_seconds: float, report: RecoveryReport) -> None:
        cutoff = to_iso(utcnow() - timedelta(seconds=stale_after_seconds))
        for run in self._store.stale_runs(cutoff):
            self._store.finish_run(run.id, status=RunStatus.INTERRUPTED.value, error="recovered: stale heartbeat")
            report.runs_interrupted.append(run.id)
            self._emit("run.interrupted", "run", run.id, {"task_id": run.task_id, "reason": "stale heartbeat"})

    def requeue_running_tasks_without_live_runs(self, report: RecoveryReport) -> None:
        """A task stuck in RUNNING whose runs are all terminal (crashed worker)."""
        for task in self._store.list_tasks(status=TaskStatus.RUNNING.value, limit=10_000):
            runs = self._store.list_runs(task_id=task.id, limit=1000)
            live = [run for run in runs if run.status == RunStatus.RUNNING.value]
            if live:
                continue
            outcome = self._requeue(task.id, task.attempts, "recovered: worker died mid-run")
            if outcome == "requeued":
                report.tasks_requeued.append(task.id)
            else:
                report.tasks_failed.append(task.id)
            self._emit(f"task.{outcome}", "task", task.id, {"reason": "worker died mid-run"})

    def fail_running_tasks_with_exhausted_attempts(self, report: RecoveryReport) -> None:
        for task in self._store.list_tasks(status=TaskStatus.RUNNING.value, limit=10_000):
            if task.attempts >= task.max_attempts:
                self._store.update_task(
                    task.id, status=TaskStatus.FAILED.value, last_error="recovered: attempts exhausted"
                )
                report.tasks_failed.append(task.id)
                self._emit("task.failed", "task", task.id, {"reason": "attempts exhausted"})

    def mark_stale_agents_offline(self, stale_after_seconds: float, report: RecoveryReport) -> None:
        cutoff = to_iso(utcnow() - timedelta(seconds=stale_after_seconds))
        for agent in self._store.list_agents():
            if agent.status == AgentStatus.OFFLINE.value:
                continue
            if agent.last_heartbeat and agent.last_heartbeat < cutoff:
                self._store.update_agent(agent.id, status=AgentStatus.OFFLINE.value, current_task_id=None)
                report.agents_offline.append(agent.id)
                self._emit("agent.offline", "agent", agent.id, {})

    def recompute_schedule_times(self, report: RecoveryReport) -> None:
        from ..cron_parse import parse_cron

        now = utcnow()
        for schedule in self._store.list_schedules():
            if not schedule.enabled or schedule.next_run_at:
                continue
            nxt = parse_cron(schedule.cron).next_after(now)
            if nxt is not None:
                self._store.update_schedule(schedule.id, next_run_at=to_iso(nxt))
                report.schedules_recomputed.append(schedule.id)

    # ------------------------------------------------------------------- main

    def reconcile(self, *, stale_after_seconds: float) -> RecoveryReport:
        report = RecoveryReport()
        self.interrupt_stale_runs(stale_after_seconds, report)
        self.requeue_running_tasks_without_live_runs(report)
        self.fail_running_tasks_with_exhausted_attempts(report)
        self.mark_stale_agents_offline(stale_after_seconds, report)
        self.recompute_schedule_times(report)
        if self._logger is not None and report.changed:
            self._logger.info("recovery reconciled state: %s", report.as_dict())
        return report