"""Recovery: reconcile durable state into a resumable shape, idempotently."""

from __future__ import annotations

from datetime import timedelta

from codex_orchestrator.events import EventBus
from codex_orchestrator.models import AgentStatus, RunStatus, TaskStatus
from codex_orchestrator.resilience.recovery import RecoveryManager
from codex_orchestrator.resilience.retry import RetryPolicy
from codex_orchestrator.timeutil import to_iso, utcnow


def _manager(store, events=None) -> RecoveryManager:
    return RecoveryManager(store, retry_policy=RetryPolicy(max_attempts=3, base_delay=0.0, jitter=0.0),
                           event_bus=events or EventBus(store))


def _running(store):
    goal = store.create_goal(title="G")
    task = store.create_task(goal_id=goal.id, title="t")
    claimed = store.claim_next_task(worker="w1", agent_id=None)
    assert claimed is not None
    return task, claimed.run


def test_stale_run_is_interrupted_and_task_requeued_with_backoff(store) -> None:
    task, run = _running(store)
    store.update_run(run.id, heartbeat_at=to_iso(utcnow() - timedelta(minutes=30)))
    report = _manager(store).reconcile(stale_after_seconds=60)
    assert report.runs_interrupted == [run.id]
    assert report.tasks_requeued == [task.id]
    refreshed = store.get_task(task.id)
    assert refreshed.status == TaskStatus.PENDING.value
    assert refreshed.scheduled_for is not None  # the persisted backoff
    assert store.get_run(run.id).status == RunStatus.INTERRUPTED.value


def test_running_task_with_terminal_runs_is_rescued(store) -> None:
    task, run = _running(store)
    store.finish_run(run.id, status=RunStatus.CANCELLED.value)  # worker died after the run ended
    report = _manager(store).reconcile(stale_after_seconds=10_000)
    assert task.id in report.tasks_requeued
    assert store.get_task(task.id).status == TaskStatus.PENDING.value


def test_exhausted_attempts_fail_instead_of_requeueing(store) -> None:
    task, run = _running(store)
    store.update_run(run.id, heartbeat_at=to_iso(utcnow() - timedelta(minutes=30)))
    store.update_task(task.id, attempts=3, max_attempts=3)
    report = _manager(store).reconcile(stale_after_seconds=60)
    assert task.id in report.tasks_failed
    assert store.get_task(task.id).status == TaskStatus.FAILED.value


def test_stale_agents_go_offline(store) -> None:
    agent = store.register_agent(name="ghost", roles=["worker"])
    store.update_agent(agent.id, last_heartbeat=to_iso(utcnow() - timedelta(hours=2)))
    report = _manager(store).reconcile(stale_after_seconds=60)
    assert agent.id in report.agents_offline
    assert store.get_agent(agent.id).status == AgentStatus.OFFLINE.value


def test_schedule_next_run_is_backfilled(store) -> None:
    schedule = store.create_schedule(name="daily", cron="0 9 * * *", prompt="standup")
    report = _manager(store).reconcile(stale_after_seconds=10_000)
    assert schedule.id in report.schedules_recomputed
    assert store.get_schedule(schedule.id).next_run_at is not None


def test_reconcile_is_idempotent_on_healthy_state(store) -> None:
    goal = store.create_goal(title="G")
    task = store.create_task(goal_id=goal.id, title="t")
    claimed = store.claim_next_task(worker="w1", agent_id=None)
    assert claimed is not None
    manager = _manager(store)
    first = manager.reconcile(stale_after_seconds=3600)
    assert not first.changed
    second = manager.reconcile(stale_after_seconds=3600)
    assert not second.changed
    assert store.get_task(task.id).status == TaskStatus.RUNNING.value


def test_completed_work_survives_reconcile(store) -> None:
    goal = store.create_goal(title="G")
    task = store.create_task(goal_id=goal.id, title="t")
    claimed = store.claim_next_task(worker="w1", agent_id=None)
    assert claimed is not None
    store.finish_run(claimed.run.id, status=RunStatus.SUCCEEDED.value)
    store.update_task(task.id, status="succeeded")
    report = _manager(store).reconcile(stale_after_seconds=1)
    assert report.tasks_requeued == []
    assert report.tasks_failed == []
    assert store.get_task(task.id).status == TaskStatus.SUCCEEDED.value