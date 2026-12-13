"""Control operations: pause, resume, cancel, retry, and the status snapshot."""

from __future__ import annotations

from codex_orchestrator import commands
from codex_orchestrator.models import RunStatus, TaskStatus


def _goal_with_task(store):
    goal = store.create_goal(title="G")
    task = store.create_task(goal_id=goal.id, title="t")
    return goal, task


def test_pause_goal_blocks_claims_but_not_running_work(store) -> None:
    goal, task = _goal_with_task(store)
    claimed = store.claim_next_task(worker="w", agent_id=None)
    assert claimed is not None
    result = commands.pause(store, "goal", goal.id)
    assert result["paused"] is True
    assert store.get_goal(goal.id).paused is True
    assert store.claim_next_task(worker="w", agent_id=None) is None
    # the already-claimed run keeps going
    assert store.get_task(task.id).status == TaskStatus.RUNNING.value
    commands.resume(store, "goal", goal.id)
    assert store.get_goal(goal.id).paused is False


def test_cancel_goal_cancels_pending_tasks_and_asks_runs_to_stop(store) -> None:
    goal, _task = _goal_with_task(store)
    other = store.create_task(goal_id=goal.id, title="t2")
    claimed = store.claim_next_task(worker="w", agent_id=None)
    assert claimed is not None
    result = commands.cancel(store, "goal", goal.id)
    assert result["tasks_cancelled"] == 1  # the pending one
    assert result["runs_cancel_requested"] == 1
    assert store.get_task(other.id).status == TaskStatus.CANCELLED.value
    assert store.get_run(claimed.run.id).cancel_requested is True
    assert store.get_goal(goal.id).status == "cancelled"


def test_cancel_task_keeps_running_when_asked(store) -> None:
    _goal, task = _goal_with_task(store)
    claimed = store.claim_next_task(worker="w", agent_id=None)
    assert claimed is not None
    result = commands.cancel(store, "task", task.id, cancel_running=False)
    assert result["runs_cancel_requested"] == 0
    assert result["tasks_cancelled"] == 0  # running tasks are not force-cancelled


def test_retry_resets_attempts_and_clears_error(store) -> None:
    _goal, task = _goal_with_task(store)
    store.update_task(task.id, status="running")
    store.update_task(task.id, status="failed", last_error="boom")
    store.update_task(task.id, attempts=5)
    result = commands.retry(store, task.id)
    assert result["requeued"] is True
    refreshed = store.get_task(task.id)
    assert refreshed.status == TaskStatus.PENDING.value
    assert refreshed.attempts == 0
    assert refreshed.last_error is None


def test_retry_refuses_when_dependencies_unmet(store) -> None:
    goal = store.create_goal(title="G")
    first = store.create_task(goal_id=goal.id, title="first")
    second = store.create_task(goal_id=goal.id, title="second", depends_on=[first.id])
    store.update_task(second.id, status="cancelled")
    result = commands.retry(store, second.id)
    assert result["requeued"] is False
    assert "dependencies unmet" in result["reason"]


def test_status_snapshot_shape(store) -> None:
    _goal, _task = _goal_with_task(store)
    claimed = store.claim_next_task(worker="w", agent_id=None)
    assert claimed is not None
    snapshot = commands.status(store)
    assert snapshot["stats"]["tasks"] == 1
    assert len(snapshot["running"]) == 1
    assert snapshot["running"][0]["status"] == RunStatus.RUNNING.value
    # quota is added by the facade, not by commands.status itself
    assert "quota" not in snapshot