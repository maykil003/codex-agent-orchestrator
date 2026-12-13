"""Task dependency graph helpers.

The claim query already refuses to hand out a task whose dependencies are
unmet. This module covers the other direction: what happens to the *dependents*
when a task reaches a terminal state, plus pure graph queries for the dashboard
and the planner.
"""

from __future__ import annotations

from collections.abc import Iterable

from .errors import DependencyCycleError
from .models import Task, TaskStatus


def terminal_dependents_status(dependency_status: str) -> str:
    """Dependents of a failed task fail; dependents of a cancelled task are cancelled."""
    if dependency_status == TaskStatus.FAILED.value:
        return TaskStatus.FAILED.value
    return TaskStatus.CANCELLED.value


def propagate_terminal(store, task: Task) -> list[str]:
    """Cascade a task's terminal state to its dependents (same goal).

    Returns the ids that were transitioned. Already-terminal dependents (for
    example one that itself failed earlier) keep their own status: the first
    terminal state wins, and the loop stops there.
    """
    changed: list[str] = []
    frontier = [task.id]
    seen = {task.id}
    while frontier:
        current = frontier.pop()
        current_task = store.get_task(current)
        new_status = terminal_dependents_status(current_task.status)
        for candidate in store.list_tasks(goal_id=current_task.goal_id, limit=10_000):
            if current not in candidate.depends_on or candidate.id in seen:
                continue
            seen.add(candidate.id)
            if candidate.status in _ACTIVE_STATUSES:
                store.update_task(
                    candidate.id,
                    status=new_status,
                    last_error=f"dependency {current} reached {current_task.status}",
                )
                changed.append(candidate.id)
                frontier.append(candidate.id)
    return changed


_ACTIVE_STATUSES = frozenset({TaskStatus.PENDING.value, TaskStatus.READY.value, TaskStatus.RUNNING.value})


def unmet_dependencies(store, task: Task) -> list[Task]:
    """Dependencies of ``task`` that have not succeeded yet."""
    unmet: list[Task] = []
    for dep_id in task.depends_on:
        dep = store.get_task(dep_id)
        if dep.status != TaskStatus.SUCCEEDED.value:
            unmet.append(dep)
    return unmet


def topological_order(tasks: Iterable[Task]) -> list[Task]:
    """Order tasks so dependencies come first; raises on a cycle."""
    remaining = {task.id: task for task in tasks}
    ordered: list[Task] = []
    resolved: set[str] = set()
    while remaining:
        ready = [
            task
            for task_id, task in remaining.items()
            if all(dep in resolved for dep in task.depends_on if dep in remaining) and
            all(dep not in remaining for dep in task.depends_on if dep not in resolved)
        ]
        if not ready:
            raise DependencyCycleError(
                "cycle among tasks: " + ", ".join(sorted(remaining))
            )
        ready.sort(key=lambda item: (-item.priority, item.created_at))
        for task in ready:
            ordered.append(task)
            resolved.add(task.id)
            del remaining[task.id]
    return ordered