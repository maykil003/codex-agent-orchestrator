"""Checkpoints: per-kind latest wins, and resume data assembly."""

from __future__ import annotations

from codex_orchestrator.checkpoint import ARTIFACTS, ATTEMPT, THREAD, CheckpointManager


def _task(store):
    goal = store.create_goal(title="G")
    return store.create_task(goal_id=goal.id, title="t")


def test_checkpoint_round_trip(store) -> None:
    manager = CheckpointManager(store)
    task = _task(store)
    manager.save(task_id=task.id, run_id=None, kind=ATTEMPT, data={"note": "one"})
    manager.save(task_id=task.id, run_id=None, kind=THREAD, data={"codex_thread_id": "thread-9"})
    latest = manager.latest(task.id, kind=THREAD)
    assert latest.data["codex_thread_id"] == "thread-9"
    assert manager.latest(task.id, kind=ATTEMPT).data["note"] == "one"
    assert manager.latest(task.id, kind=ARTIFACTS) is None


def test_resume_data_merges_kinds_with_latest_winning(store) -> None:
    manager = CheckpointManager(store)
    task = _task(store)
    manager.save(task_id=task.id, run_id=None, kind=THREAD, data={"codex_thread_id": "thread-1"})
    manager.save(task_id=task.id, run_id=None, kind=ARTIFACTS, data={"files": ["a.py"]})
    manager.save(task_id=task.id, run_id=None, kind=ATTEMPT, data={"attempt": 3})
    manager.save(task_id=task.id, run_id=None, kind=THREAD, data={"codex_thread_id": "thread-2"})
    resume = manager.resume_data(task)
    assert resume["codex_thread_id"] == "thread-2"
    assert resume["files"] == ["a.py"]
    assert resume["resumed_from_checkpoint"] is True


def test_resume_data_empty_without_checkpoints(store) -> None:
    manager = CheckpointManager(store)
    task = _task(store)
    assert manager.resume_data(task) == {}