"""The worker pool: parallel task execution with the full safety story.

Each worker thread is one agent slot. The loop is deliberately boring:

1. ask the quota manager whether anything may start,
2. atomically claim the highest-priority ready task (SQLite does the locking),
3. run one attempt through the task's executor with heartbeats and
   cooperative cancellation,
4. persist the outcome: run row, task status, checkpoint, events — and either
   schedule the retry (with backoff) or cascade failure to dependents.

Any exception is contained: the run is marked failed, the task follows the
retry policy, and the worker keeps serving.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from dataclasses import dataclass
from typing import Any

from . import dependencies, goals
from .agents import AgentCoordinator
from .checkpoint import CheckpointManager
from .errors import CancelledError, ExecutorError
from .events import EventBus
from .executors import (
    CANCELLED,
    FAILED,
    SUCCEEDED,
    TIMEOUT,
    ExecutionContext,
    ExecutorRegistry,
    TaskOutcome,
)
from .models import RunStatus, TaskStatus
from .quota import QuotaManager
from .resilience.heartbeat import HeartbeatMonitor
from .resilience.retry import RetryPolicy
from .security import WorkspaceGuard, redact
from .timeutil import to_iso, utcnow

logger = logging.getLogger("codex_orchestrator.runner")


@dataclass(frozen=True)
class WorkerSlot:
    name: str
    roles: tuple[str, ...]


class WorkerPool:
    """Owns the worker threads and the per-attempt execution logic."""

    def __init__(
        self,
        *,
        config,
        store,
        events: EventBus,
        registry: ExecutorRegistry,
        quota: QuotaManager,
        checkpoints: CheckpointManager,
        guard: WorkspaceGuard,
        heartbeat: HeartbeatMonitor,
        policy: RetryPolicy,
        logger_: logging.Logger | None = None,
    ) -> None:
        self._config = config
        self._store = store
        self._events = events
        self._registry = registry
        self._quota = quota
        self._checkpoints = checkpoints
        self._guard = guard
        self._heartbeat = heartbeat
        self._policy = policy
        self._log = logger_ or logger
        self._agents = AgentCoordinator(store, logger_=self._log)
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self._active: dict[str, str] = {}  # thread name -> task id
        self._active_lock = threading.Lock()

    # ------------------------------------------------------------------ control

    def start(self, workers: int | None = None, *, roles: tuple[str, ...] = ("worker",)) -> None:
        count = workers or self._config.core.workers
        self._stop.clear()
        host = os.uname().nodename if hasattr(os, "uname") else os.environ.get("COMPUTERNAME", "host")
        for index in range(count):
            slot = WorkerSlot(name=f"{host}-w{index + 1}", roles=roles)
            thread = threading.Thread(target=self._loop, args=(slot,), name=f"worker-{index + 1}", daemon=True)
            self._threads.append(thread)
            thread.start()
        self._log.info("worker pool started with %d slot(s)", count)

    def stop(self, timeout: float | None = None) -> None:
        self._stop.set()
        timeout = timeout if timeout is not None else self._config.core.shutdown_timeout_seconds
        deadline = time.monotonic() + timeout
        for thread in self._threads:
            thread.join(timeout=max(deadline - time.monotonic(), 0.1))
        self._threads.clear()

    @property
    def running(self) -> bool:
        return any(thread.is_alive() for thread in self._threads)

    def active_tasks(self) -> dict[str, str]:
        with self._active_lock:
            return dict(self._active)

    # --------------------------------------------------------------------- loop

    def _loop(self, slot: WorkerSlot) -> None:
        agent = self._agents.register(name=slot.name, roles=list(slot.roles), pid=os.getpid())
        poll = self._config.core.poll_interval_seconds
        while not self._stop.is_set():
            try:
                decision = self._quota.can_start()
                if not decision.allowed:
                    self._log.debug("quota blocked: %s", decision.reason)
                    self._stop.wait(min(poll, decision.retry_after_seconds or poll))
                    continue
                claimed = self._store.claim_next_task(
                    worker=slot.name,
                    agent_id=agent.id,
                    roles=list(slot.roles),
                    max_active_runs=self._config.quota.max_concurrent_tasks,
                )
                if claimed is None:
                    self._stop.wait(poll)
                    continue
                with self._active_lock:
                    self._active[slot.name] = claimed.task.id
                try:
                    self._execute(slot, agent.id, claimed)
                finally:
                    with self._active_lock:
                        self._active.pop(slot.name, None)
                    self._agents.release(agent.id)
            except Exception:
                self._log.exception("worker %s loop error", slot.name)
                self._stop.wait(poll)

    # ---------------------------------------------------------------- execution

    def _execute(self, slot: WorkerSlot, agent_id: str, claimed) -> None:
        task, run = claimed.task, claimed.run
        executor = self._registry.get(task.executor)
        ctx = ExecutionContext(
            logger=self._log,
            emit=lambda type, payload: self._events.publish(
                type, "run", entity_id=run.id, payload={"task_id": task.id, **dict(payload)}
            ),
            heartbeat=lambda: self._heartbeat.beat(run.id),
            is_cancelled=lambda: self._store.get_run(run.id).cancel_requested,
            store=self._store,
        )
        if agent_id:
            self._agents.bind(agent_id, task.id)
        self._heartbeat.beat(run.id)
        self._events.publish(
            "task.started",
            "task",
            entity_id=task.id,
            payload={"run_id": run.id, "worker": slot.name, "attempt": run.attempt, "executor": task.executor},
        )
        self._log.info("task %s started (attempt %s, executor %s)", task.title, run.attempt, task.executor)

        try:
            outcome = executor.execute(task, run, ctx)
        except CancelledError as exc:
            outcome = _cancelled_outcome(str(exc))
        except ExecutorError as exc:
            outcome = _failed_outcome(str(exc))
        except Exception as exc:
            self._log.exception("executor %s crashed on task %s", task.executor, task.id)
            outcome = _failed_outcome(f"executor error: {exc}")

        self._persist(task, run, outcome)

    def _persist(self, task, run, outcome) -> None:
        """Write run, task, checkpoint, and events for one finished attempt."""
        safe_output = redact(outcome.output)  # defence in depth: executors redact too
        excerpt = safe_output[: self._config.security.max_output_chars] if safe_output else None
        if outcome.checkpoint:
            self._checkpoints.save(task_id=task.id, run_id=run.id, kind="attempt", data=outcome.checkpoint)

        if outcome.status == SUCCEEDED:
            self._store.finish_run(
                run.id,
                status=RunStatus.SUCCEEDED.value,
                usage=outcome.usage,
                log_excerpt=excerpt,
                codex_thread_id=str(outcome.checkpoint.get("codex_thread_id")) if outcome.checkpoint else None,
            )
            self._store.update_task(
                task.id,
                status=TaskStatus.SUCCEEDED.value,
                last_error=None,
                result={"output": safe_output, "artifacts": outcome.artifacts},
            )
            if task.subgoal_id:
                goals.refresh_subgoal_state(self._store, task.subgoal_id)
            goals.refresh_goal_state(self._store, task.goal_id)
            self._events.publish(
                "task.succeeded",
                "task",
                entity_id=task.id,
                payload={"run_id": run.id, "attempt": run.attempt, "usage": outcome.usage},
            )
            self._log.info("task %s succeeded (attempt %s)", task.title, run.attempt)
            return

        if outcome.status == CANCELLED:
            self._store.finish_run(run.id, status=RunStatus.CANCELLED.value, error=outcome.error, log_excerpt=excerpt)
            self._store.update_task(task.id, status=TaskStatus.CANCELLED.value, last_error=outcome.error)
            goals.refresh_goal_state(self._store, task.goal_id)
            self._events.publish(
                "task.cancelled", "task", entity_id=task.id, payload={"run_id": run.id, "error": outcome.error}
            )
            self._log.warning("task %s cancelled: %s", task.title, outcome.error)
            return

        status = RunStatus.TIMEOUT.value if outcome.status == TIMEOUT else RunStatus.FAILED.value
        self._store.finish_run(run.id, status=status, error=outcome.error, log_excerpt=excerpt)
        self._events.publish(
            "task.attempt_failed",
            "task",
            entity_id=task.id,
            level="warning",
            payload={"run_id": run.id, "attempt": run.attempt, "error": outcome.error, "status": outcome.status},
        )
        attempt = self._store.get_task(task.id).attempts
        retryable = outcome.error is None or outcome.retryable is not False
        if self._policy.should_retry(attempt, ExecutorError(outcome.error or "") if outcome.error else None) and retryable:
            next_run = self._policy.next_run_at(attempt)
            self._store.update_task(
                task.id,
                status=TaskStatus.PENDING.value,
                last_error=outcome.error,
                scheduled_for=next_run,
            )
            self._events.publish(
                "task.retry_scheduled",
                "task",
                entity_id=task.id,
                level="warning",
                payload={"attempt": attempt, "next_run_at": next_run},
            )
            self._log.warning("task %s failed (attempt %s); retry at %s", task.title, attempt, next_run)
            return

        self._store.update_task(task.id, status=TaskStatus.FAILED.value, last_error=outcome.error)
        dependents = dependencies.propagate_terminal(self._store, self._store.get_task(task.id))
        if task.subgoal_id:
            goals.refresh_subgoal_state(self._store, task.subgoal_id)
        goals.refresh_goal_state(self._store, task.goal_id)
        self._events.publish(
            "task.failed",
            "task",
            entity_id=task.id,
            level="error",
            payload={"run_id": run.id, "attempt": attempt, "error": outcome.error, "dependents": dependents},
        )
        self._log.error("task %s failed permanently: %s", task.title, outcome.error)


def _cancelled_outcome(message: str) -> TaskOutcome:
    return TaskOutcome(status=CANCELLED, error=message)


def _failed_outcome(message: str) -> TaskOutcome:
    return TaskOutcome(status=FAILED, error=message)


def worker_banner(store, config) -> dict[str, Any]:
    """One-line context for logs when a worker starts."""
    return {"workers": config.core.workers, "tasks": store.stats()["tasks"], "started_at": to_iso(utcnow())}