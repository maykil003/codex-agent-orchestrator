"""The cron scheduler: time-triggered goals with durable due-times.

A schedule row stores the cron expression, the prompt to run, and a goal
template. Every tick, due schedules fire: a goal is created from the template
(or a skeleton plan derived from the prompt), then ``next_run_at`` advances.
Because ``next_run_at`` is durable, a restart never loses or double-fires a
schedule: a missed window fires once on the next tick and then moves on.
"""

from __future__ import annotations

import logging
import threading
from datetime import timedelta

from .cron_parse import parse_cron
from .events import EventBus
from .goals import GoalSpec, create_goal_from_spec
from .models import Schedule
from .planner import skeleton_plan
from .timeutil import to_iso, utcnow


class CronScheduler:
    """Fires due schedules and keeps ``next_run_at`` moving."""

    def __init__(self, store, events: EventBus | None = None, logger: logging.Logger | None = None) -> None:
        self._store = store
        self._events = events
        self._log = logger or logging.getLogger("codex_orchestrator.scheduler")
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # ------------------------------------------------------------------ control

    def start(self, interval_seconds: float = 30.0) -> None:
        if self._thread is not None:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, args=(interval_seconds,), name="scheduler", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5.0)
            self._thread = None

    def _loop(self, interval: float) -> None:
        while not self._stop.wait(interval):
            try:
                self.tick()
            except Exception:
                self._log.exception("scheduler tick failed")

    # ---------------------------------------------------------------------- ops

    def tick(self) -> list[str]:
        """Fire every due schedule once; return the goal ids created."""
        fired: list[str] = []
        now = utcnow()
        for schedule in self._store.due_schedules(to_iso(now)):
            goal = self._fire(schedule, now)
            fired.append(goal.id)
        return fired

    def _fire(self, schedule: Schedule, now) -> GoalSpec:
        parsed = parse_cron(schedule.cron)
        nxt = parsed.next_after(now)
        template = dict(schedule.goal_template)
        if template:
            spec = _spec_from_template(schedule.prompt, template)
        else:
            spec = skeleton_plan(schedule.name, schedule.prompt)
        goal = create_goal_from_spec(self._store, spec)
        self._store.update_schedule(
            schedule.id,
            last_run_at=to_iso(now),
            next_run_at=to_iso(nxt) if nxt else None,
        )
        if self._events is not None:
            self._events.publish(
                "schedule.fired",
                "schedule",
                entity_id=schedule.id,
                payload={"goal_id": goal.id, "next_run_at": to_iso(nxt) if nxt else None},
            )
        self._log.info("schedule %s fired goal %s; next run %s", schedule.name, goal.id, nxt)
        return goal

    def recompute_next_runs(self) -> int:
        """Backfill missing next_run_at for enabled schedules."""
        from .cron_parse import parse_cron as _parse

        count = 0
        for schedule in self._store.list_schedules():
            if schedule.enabled and not schedule.next_run_at:
                nxt = _parse(schedule.cron).next_after(utcnow())
                if nxt is not None:
                    self._store.update_schedule(schedule.id, next_run_at=to_iso(nxt))
                    count += 1
        return count

    def preview(self, cron: str, count: int = 5) -> list[str]:
        """Next ``count`` run times for a cron expression (for the CLI)."""
        parsed = parse_cron(cron)
        current = utcnow()
        results: list[str] = []
        for _ in range(count):
            nxt = parsed.next_after(current)
            if nxt is None:
                break
            results.append(to_iso(nxt))
            current = nxt + timedelta(minutes=1)
        return results


def _spec_from_template(prompt: str, template: dict) -> GoalSpec:
    from .goals import parse_goal_spec

    data = dict(template)
    data.setdefault("title", prompt[:60] or "scheduled goal")
    return parse_goal_spec(data)