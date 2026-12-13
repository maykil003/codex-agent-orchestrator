"""Heartbeat stamps and stale-run detection."""

from __future__ import annotations

from datetime import timedelta

from codex_orchestrator.models import RunStatus
from codex_orchestrator.resilience.heartbeat import HeartbeatMonitor
from codex_orchestrator.timeutil import to_iso, utcnow


def _running(store):
    goal = store.create_goal(title="G")
    store.create_task(goal_id=goal.id, title="t")
    claimed = store.claim_next_task(worker="w1", agent_id=None)
    assert claimed is not None
    return claimed.run.id


def test_beat_refreshes_the_stamp(store) -> None:
    run_id = _running(store)
    store.update_run(run_id, heartbeat_at=to_iso(utcnow() - timedelta(hours=1)))
    monitor = HeartbeatMonitor(store, interval_seconds=1.0, stale_after_seconds=60.0)
    monitor.beat(run_id)
    assert store.get_run(run_id).heartbeat_at > to_iso(utcnow() - timedelta(seconds=30))


def test_beat_all_refreshes_every_live_run(store) -> None:
    first = _running(store)
    goal = store.create_goal(title="G2")
    store.create_task(goal_id=goal.id, title="t2")
    claimed = store.claim_next_task(worker="w1", agent_id=None)
    assert claimed is not None
    for run_id in (first, claimed.run.id):
        store.update_run(run_id, heartbeat_at=to_iso(utcnow() - timedelta(hours=1)))
    HeartbeatMonitor(store).beat_all()
    for run in store.list_runs(status=RunStatus.RUNNING.value):
        assert run.heartbeat_at > to_iso(utcnow() - timedelta(seconds=30))


def test_detect_stale_interrupts_and_notifies(store) -> None:
    run_id = _running(store)
    store.update_run(run_id, heartbeat_at=to_iso(utcnow() - timedelta(minutes=10)))
    events: list[tuple[str, str]] = []
    monitor = HeartbeatMonitor(store, stale_after_seconds=60.0, on_stale=lambda r, t: events.append((r, t)))
    stale = monitor.detect_stale()
    assert stale == [(run_id, store.get_run(run_id).task_id)]
    assert events == stale
    assert store.get_run(run_id).status == RunStatus.INTERRUPTED.value
    assert monitor.detect_stale() == []  # idempotent


def test_fresh_runs_are_left_alone(store) -> None:
    run_id = _running(store)
    monitor = HeartbeatMonitor(store, stale_after_seconds=3600.0)
    assert monitor.detect_stale() == []
    assert store.get_run(run_id).status == RunStatus.RUNNING.value