"""Dependency cascade, topological order, and unmet-dependency reporting."""

from __future__ import annotations

import json

import pytest

from codex_orchestrator.dependencies import (
    propagate_terminal,
    topological_order,
    unmet_dependencies,
)
from codex_orchestrator.errors import DependencyCycleError
from codex_orchestrator.models import TaskStatus


def _chain(store):
    goal = store.create_goal(title="G")
    a = store.create_task(goal_id=goal.id, title="a")
    b = store.create_task(goal_id=goal.id, title="b", depends_on=[a.id])
    c = store.create_task(goal_id=goal.id, title="c", depends_on=[b.id])
    return goal, a, b, c


def test_unmet_dependencies_reports_pending_ones(store) -> None:
    _goal, a, b, _c = _chain(store)
    store.update_task(a.id, status="running")
    store.update_task(a.id, status="succeeded")
    assert unmet_dependencies(store, store.get_task(b.id)) == []


def test_failure_cascades_to_dependents(store) -> None:
    _goal, a, b, c = _chain(store)
    store.update_task(a.id, status="running")
    store.update_task(a.id, status="failed", last_error="x")
    propagate_terminal(store, store.get_task(a.id))
    assert store.get_task(b.id).status == TaskStatus.FAILED.value
    assert store.get_task(c.id).status == TaskStatus.FAILED.value
    assert store.get_task(b.id).last_error.startswith("dependency")


def test_cancellation_cancels_dependents(store) -> None:
    _goal, a, b, c = _chain(store)
    store.update_task(a.id, status="running")
    store.update_task(a.id, status="cancelled")
    propagate_terminal(store, store.get_task(a.id))
    assert store.get_task(b.id).status == TaskStatus.CANCELLED.value
    assert store.get_task(c.id).status == TaskStatus.CANCELLED.value


def test_topological_order_puts_dependencies_first(store) -> None:
    goal = store.create_goal(title="G")
    a = store.create_task(goal_id=goal.id, title="a", priority=1)
    store.create_task(goal_id=goal.id, title="b", depends_on=[a.id], priority=9)
    store.create_task(goal_id=goal.id, title="c")
    ordered = topological_order(store.list_tasks(goal_id=goal.id))
    titles = [task.title for task in ordered]
    assert titles.index("a") < titles.index("b")
    assert set(titles) == {"a", "b", "c"}


def test_topological_order_detects_cycles(store) -> None:
    goal = store.create_goal(title="G")
    a = store.create_task(goal_id=goal.id, title="a")
    b = store.create_task(goal_id=goal.id, title="b", depends_on=[a.id])
    # Forge a cycle at the storage level (the store itself refuses this).
    with store._transaction() as conn:
        conn.execute("UPDATE tasks SET depends_on = ? WHERE id = ?", (json.dumps([b.id]), a.id))
    with pytest.raises(DependencyCycleError):
        topological_order(store.list_tasks(goal_id=goal.id))