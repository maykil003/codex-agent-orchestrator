"""The orchestrator facade: one object wiring the whole system together.

Construction order matters and is deliberate:

1. config (validated) -> store (migrated) -> event bus (durable);
2. security guard, quota manager, retry policy, checkpoints;
3. executors: the Codex SDK executor plus the deterministic mock executor, and
   any plugin executors;
4. resilience: heartbeat monitor (with stale-run recovery wired in), recovery
   manager, cron scheduler;
5. the worker pool and (optionally) the dashboard server.

``start()`` reconciles durable state first, so a crash-restart resumes instead of
re-running: interrupted tasks re-enter the queue with backoff, and tasks with a
Codex thread checkpoint resume that thread.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from . import commands, goals
from .agents import AgentCoordinator
from .checkpoint import CheckpointManager
from .codex.auth import AuthStatus, probe_auth
from .codex.client import CodexClient
from .config import OrchestratorConfig, load_config
from .db import Store
from .events import EventBus
from .executors import CodexExecutor, ExecutorRegistry, MockExecutor
from .models import Goal, Schedule
from .plugins import PluginManager, build_context
from .quota import QuotaManager
from .resilience.health import CheckOutcome, HealthChecker, HealthStatus
from .resilience.heartbeat import HeartbeatMonitor
from .resilience.recovery import RecoveryManager, RecoveryReport
from .resilience.retry import RetryPolicy
from .runner import WorkerPool
from .scheduler import CronScheduler
from .security import WorkspaceGuard
from .timeutil import to_iso, utcnow

logger = logging.getLogger("codex_orchestrator")


class Orchestrator:
    """The narrow waist of the whole project."""

    def __init__(
        self,
        config: OrchestratorConfig | None = None,
        *,
        config_path: str | Path | None = None,
        home: str | Path | None = None,
    ) -> None:
        self.config = config or load_config(config_path, home=home)
        self.config.ensure_home()
        self.log = logger
        self.store = Store(self.config.core.db_path).connect()
        self.events = EventBus(self.store)
        self.guard = WorkspaceGuard(self.config.security.allowed_workspaces, self.config.core.home)
        self.quota = QuotaManager(self.store, self.config.quota)
        self.policy = RetryPolicy(
            max_attempts=self.config.quota.retry_max_attempts,
            base_delay=self.config.quota.retry_base_delay_seconds,
            max_delay=self.config.quota.retry_max_delay_seconds,
            jitter=self.config.quota.retry_jitter,
        )
        self.checkpoints = CheckpointManager(self.store, self.events)
        self.agents = AgentCoordinator(self.store, logger_=self.log)

        self.executors = ExecutorRegistry()
        self.executors.register(
            CodexExecutor(self.config, CodexClient(self.config.codex, self.log), self.checkpoints, self.guard, self.log)
        )
        self.executors.register(MockExecutor())

        self.recovery = RecoveryManager(self.store, retry_policy=self.policy, event_bus=self.events, logger=self.log)
        self.heartbeat = HeartbeatMonitor(
            self.store,
            interval_seconds=self.config.core.heartbeat_interval_seconds,
            stale_after_seconds=self.config.core.stale_run_seconds,
            on_stale=lambda run_id, task_id: self.events.warning(
                "run.stale", "run", entity_id=run_id, payload={"task_id": task_id}
            ),
        )
        self.scheduler = CronScheduler(self.store, self.events, self.log)
        self.pool = WorkerPool(
            config=self.config,
            store=self.store,
            events=self.events,
            registry=self.executors,
            quota=self.quota,
            checkpoints=self.checkpoints,
            guard=self.guard,
            heartbeat=self.heartbeat,
            policy=self.policy,
            logger_=self.log,
        )
        self.plugins = PluginManager(
            build_context(config=self.config, store=self.store, events=self.events, registry=self.executors)
        )
        self._dashboard = None
        self._started = False
        self._closing = False

    # -------------------------------------------------------------- life cycle

    def load_plugins(self) -> list[str]:
        return self.plugins.load_all()

    def start(
        self,
        *,
        workers: int | None = None,
        dashboard: bool | None = None,
        roles: tuple[str, ...] = ("worker",),
    ) -> Orchestrator:
        """Reconcile durable state, then start heartbeat, scheduler, workers."""
        if self._started:
            return self
        self.load_plugins()
        self.reconcile()
        self.heartbeat.start()
        if self.config.scheduler.enabled:
            self.scheduler.start(self.config.scheduler.check_interval_seconds)
        self.pool.start(workers, roles=roles)
        if dashboard is None:
            dashboard = self.config.dashboard.enabled
        if dashboard:
            from .dashboard import serve_in_thread

            self._dashboard = serve_in_thread(self)
        self._started = True
        self.log.info("orchestrator started: workers=%s dashboard=%s", workers or self.config.core.workers, dashboard)
        return self

    def stop(self) -> None:
        self.pool.stop()
        self.heartbeat.stop()
        self.scheduler.stop()
        if self._dashboard is not None:
            self._dashboard.shutdown()
            self._dashboard = None
        self._started = False
        self._closing = True

    def close(self) -> None:
        self.stop()
        self.store.close()

    def __enter__(self) -> Orchestrator:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def run_forever(
        self,
        *,
        workers: int | None = None,
        dashboard: bool | None = None,
        roles: tuple[str, ...] = ("worker",),
    ) -> None:
        """Start and block until interrupted; a second Ctrl-C stops gracefully."""
        import time

        self.start(workers=workers, dashboard=dashboard, roles=roles)
        try:
            while self._started:
                time.sleep(0.5)
        except KeyboardInterrupt:
            self.log.info("shutting down")
            self.stop()

    # ----------------------------------------------------------------- recovery

    def reconcile(self) -> RecoveryReport:
        return self.recovery.reconcile(stale_after_seconds=self.config.core.stale_run_seconds)

    # --------------------------------------------------------------------- goals

    def add_goal_file(self, path: str | Path) -> Goal:
        spec = goals.load_goal_spec(path)
        goal = goals.create_goal_from_spec(self.store, spec)
        self.events.publish("goal.created", "goal", entity_id=goal.id, payload={"title": goal.title, "source": str(path)})
        return goal

    def add_goal(self, *, title: str, prompt: str = "", description: str = "", priority: int = 0) -> Goal:
        """A goal with one task, or the skeleton plan when no prompt is given."""
        if prompt:
            spec = goals.GoalSpec(
                title=title,
                description=description,
                priority=priority,
                tasks=(goals.TaskSpec(title=title, prompt=prompt),),
            )
        else:
            from .planner import skeleton_plan

            spec = skeleton_plan(title, description, priority=priority)
        goal = goals.create_goal_from_spec(self.store, spec)
        self.events.publish("goal.created", "goal", entity_id=goal.id, payload={"title": goal.title})
        return goal

    def create_schedule(self, *, name: str, cron: str, prompt: str, template: dict | None = None) -> Schedule:
        from .cron_parse import parse_cron

        nxt = parse_cron(cron).next_after(utcnow())
        schedule = self.store.create_schedule(
            name=name, cron=cron, prompt=prompt, goal_template=template or {}, next_run_at=to_iso(nxt) if nxt else None
        )
        self.events.publish("schedule.created", "schedule", entity_id=schedule.id, payload={"cron": cron, "name": name})
        return schedule

    # ------------------------------------------------------------------ control

    def pause(self, kind: str, target_id: str) -> dict[str, Any]:
        result = commands.pause(self.store, kind, target_id)  # type: ignore[arg-type]
        self.events.publish("control.paused", kind, entity_id=target_id, payload=result)
        return result

    def resume(self, kind: str, target_id: str) -> dict[str, Any]:
        result = commands.resume(self.store, kind, target_id)  # type: ignore[arg-type]
        self.events.publish("control.resumed", kind, entity_id=target_id, payload=result)
        return result

    def cancel(self, kind: str, target_id: str, *, cancel_running: bool = True) -> dict[str, Any]:
        result = commands.cancel(self.store, kind, target_id, cancel_running=cancel_running)  # type: ignore[arg-type]
        self.events.publish("control.cancelled", kind, entity_id=target_id, payload=result)
        return result

    def retry(self, task_id: str) -> dict[str, Any]:
        result = commands.retry(self.store, task_id)
        self.events.publish("control.retry", "task", entity_id=task_id, payload=result)
        return result

    def status(self, *, limit: int = 25) -> dict[str, Any]:
        snapshot = commands.status(self.store, limit=limit)
        snapshot["quota"] = self.quota.snapshot()
        snapshot["agents_fleet"] = self.agents.fleet()
        return snapshot

    # -------------------------------------------------------------------- health

    def health(self) -> list[CheckOutcome]:
        return HealthChecker(self.config, self.store).run_all()

    def auth_status(self) -> AuthStatus:
        return probe_auth(self.config.codex.binary)

    def app_server_probe(self) -> dict[str, Any]:
        from .codex.app_server import probe_app_server

        return probe_app_server(self.config.codex.binary).as_dict()

    def prune_events(self) -> int:
        return self.store.prune_events(self.config.core.event_retention)

    @property
    def healthy(self) -> bool:
        outcomes = self.health()
        return all(outcome.status != HealthStatus.ERROR for outcome in outcomes)


def open_orchestrator(
    config_path: str | Path | None = None,
    *,
    home: str | Path | None = None,
    overrides: dict[str, Any] | None = None,
) -> Orchestrator:
    """Convenience constructor used by the CLI and tests."""
    config = load_config(config_path, home=home, overrides=overrides)
    return Orchestrator(config)