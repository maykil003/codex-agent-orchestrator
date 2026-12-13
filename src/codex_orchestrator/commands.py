"""User-facing control operations: pause, resume, cancel, retry, and status.

Shared by the CLI and the dashboard API so both surfaces behave identically.
Each operation returns a plain summary dict the callers render as text or JSON.
"""

from __future__ import annotations

from typing import Any, Literal

from . import dependencies
from .models import RunStatus, TaskStatus
from .timeutil import to_iso, utcnow

TargetKind = Literal["goal", "subgoal", "task"]


def _count_tasks(store, goal_id: str, statuses: tuple[str, ...]) -> int:
    return sum(1 for task in store.list_tasks(goal_id=goal_id, limit=10_000) if task.status in statuses)


def pause(store, kind: TargetKind, target_id: str) -> dict[str, Any]:
    """Pause a goal or task: no new claims for it; running run keeps going."""
    if kind == "goal":
        goal = store.get_goal(target_id)
        store.update_goal(target_id, paused=True)
        blocked = _count_tasks(store, goal.id, (TaskStatus.PENDING.value, TaskStatus.READY.value))
        return {"target": f"goal {target_id}", "paused": True, "tasks_blocked": blocked}
    if kind == "subgoal":
        subgoal = store.get_subgoal(target_id)
        store.update_subgoal(target_id, paused=True)
        return {"target": f"subgoal {target_id}", "paused": True, "goal": subgoal.goal_id}
    task = store.get_task(target_id)
    store.update_task(target_id, paused=True)
    return {"target": f"task {target_id}", "paused": True, "status": task.status}


def resume(store, kind: TargetKind, target_id: str) -> dict[str, Any]:
    """Resume a paused goal or task."""
    if kind == "goal":
        store.get_goal(target_id)
        store.update_goal(target_id, paused=False)
        return {"target": f"goal {target_id}", "paused": False}
    if kind == "subgoal":
        store.get_subgoal(target_id)
        store.update_subgoal(target_id, paused=False)
        return {"target": f"subgoal {target_id}", "paused": False}
    store.get_task(target_id)
    store.update_task(target_id, paused=False)
    return {"target": f"task {target_id}", "paused": False}


def cancel(store, kind: TargetKind, target_id: str, *, cancel_running: bool = True) -> dict[str, Any]:
    """Cancel a goal or task tree. Pending work stops immediately; a running
    run is asked to stop cooperatively (workers poll the cancel flag)."""
    cancelled_tasks = 0
    cancel_requested = 0
    if kind == "goal":
        goal = store.get_goal(target_id)
        store.update_goal(target_id, status="cancelled")
        for task in store.list_tasks(goal_id=goal.id, limit=10_000):
            if task.status in (TaskStatus.PENDING.value, TaskStatus.READY.value, TaskStatus.FAILED.value):
                store.update_task(task.id, status=TaskStatus.CANCELLED.value)
                cancelled_tasks += 1
        for subgoal in store.list_subgoals(goal.id):
            store.update_subgoal(subgoal.id, status="cancelled")
    elif kind == "subgoal":
        subgoal = store.get_subgoal(target_id)
        store.update_subgoal(target_id, status="cancelled")
        for task in store.list_tasks(subgoal_id=target_id, limit=10_000):
            if task.status in (TaskStatus.PENDING.value, TaskStatus.READY.value, TaskStatus.FAILED.value):
                store.update_task(task.id, status=TaskStatus.CANCELLED.value)
                cancelled_tasks += 1
    else:
        task = store.get_task(target_id)
        if task.status not in (TaskStatus.SUCCEEDED.value, TaskStatus.RUNNING.value, TaskStatus.CANCELLED.value):
            store.update_task(task.id, status=TaskStatus.CANCELLED.value)
            cancelled_tasks += 1

    if cancel_running:
        for run in store.list_runs(status=RunStatus.RUNNING.value, limit=10_000):
            task = store.get_task(run.task_id)
            if kind == "goal" and task.goal_id != target_id:
                continue
            if kind == "subgoal" and task.subgoal_id != target_id:
                continue
            if kind == "task" and task.id != target_id:
                continue
            store.request_run_cancel(run.id)
            cancel_requested += 1
    return {
        "target": f"{kind} {target_id}",
        "cancelled": True,
        "tasks_cancelled": cancelled_tasks,
        "runs_cancel_requested": cancel_requested,
    }


def retry(store, task_id: str) -> dict[str, Any]:
    """Requeue a failed or cancelled task: attempts reset, deps must hold."""
    task = store.get_task(task_id)
    if task.status in (TaskStatus.RUNNING.value,):
        return {"target": f"task {task_id}", "requeued": False, "reason": "task is running"}
    unmet = dependencies.unmet_dependencies(store, task)
    if unmet:
        return {
            "target": f"task {task_id}",
            "requeued": False,
            "reason": "dependencies unmet: " + ", ".join(dep.id for dep in unmet),
        }
    store.update_task(
        task_id,
        status=TaskStatus.PENDING.value,
        attempts=0,
        paused=False,
        last_error=None,
        scheduled_for=None,
    )
    return {"target": f"task {task_id}", "requeued": True}


def status(store, *, limit: int = 20) -> dict[str, Any]:
    """A snapshot for ``codex-orchestrator status`` and the dashboard."""
    stats = store.stats()
    running = store.list_runs(status=RunStatus.RUNNING.value, limit=limit)
    ready = store.ready_tasks(limit=limit)
    agents = store.list_agents()
    schedules = store.list_schedules()
    events = store.list_events(limit=limit)
    return {
        "generated_at": to_iso(utcnow()),
        "stats": stats,
        "running": [_run_view(run) for run in running],
        "ready": [_task_view(task) for task in ready],
        "agents": [
            {
                "id": agent.id,
                "name": agent.name,
                "status": agent.status,
                "roles": agent.roles,
                "current_task_id": agent.current_task_id,
                "last_heartbeat": agent.last_heartbeat,
            }
            for agent in agents
        ],
        "schedules": [
            {
                "id": schedule.id,
                "name": schedule.name,
                "cron": schedule.cron,
                "enabled": schedule.enabled,
                "next_run_at": schedule.next_run_at,
                "last_run_at": schedule.last_run_at,
            }
            for schedule in schedules
        ],
        "events": [
            {"id": event.id, "ts": event.ts, "type": event.type, "entity": event.entity, "level": event.level}
            for event in events
        ],
    }


def _task_view(task) -> dict[str, Any]:
    return {
        "id": task.id,
        "title": task.title,
        "status": task.status,
        "goal_id": task.goal_id,
        "subgoal_id": task.subgoal_id,
        "priority": task.priority,
        "attempts": task.attempts,
        "max_attempts": task.max_attempts,
        "agent_role": task.agent_role,
        "paused": task.paused,
        "depends_on": task.depends_on,
        "scheduled_for": task.scheduled_for,
        "last_error": task.last_error,
    }


def _run_view(run) -> dict[str, Any]:
    return {
        "id": run.id,
        "task_id": run.task_id,
        "attempt": run.attempt,
        "status": run.status,
        "worker": run.worker,
        "codex_thread_id": run.codex_thread_id,
        "started_at": run.started_at,
        "cancel_requested": run.cancel_requested,
    }