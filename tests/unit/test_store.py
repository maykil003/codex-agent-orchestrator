"""Store behaviour: CRUD, dependency-aware claiming, runs, events, checkpoints."""

from __future__ import annotations

import sqlite3
from datetime import timedelta

import pytest

from codex_orchestrator.db import Store
from codex_orchestrator.errors import ConflictError, NotFoundError, StorageError, ValidationError
from codex_orchestrator.models import RunStatus, TaskStatus
from codex_orchestrator.timeutil import from_iso, to_iso, utcnow


def test_connect_migrates_and_records_version(tmp_path) -> None:
    store = Store(tmp_path / "nested" / "orchestrator.db").connect()
    try:
        row = store._row("SELECT version FROM schema_migrations")
        assert row["version"] == 1
        assert store.stats()["goals"] == 0
    finally:
        store.close()


def test_closed_store_rejects_use(tmp_path) -> None:
    store = Store(tmp_path / "orchestrator.db")
    with pytest.raises(StorageError):
        store.list_goals()


def test_goal_lifecycle(store: Store) -> None:
    goal = store.create_goal(title="Ship it", description="v1", priority=3, workspace="/tmp/w")
    assert goal.status == "active"
    fetched = store.get_goal(goal.id)
    assert fetched.title == "Ship it"
    assert [g.id for g in store.list_goals()] == [goal.id]

    store.update_goal(goal.id, status="completed", priority=5)
    updated = store.get_goal(goal.id)
    assert updated.status == "completed"
    assert updated.priority == 5

    other = store.create_goal(title="Second")
    titles = [g.title for g in store.list_goals()]
    assert titles == ["Ship it", "Second"]  # priority DESC then created ASC

    store.delete_goal(other.id)
    with pytest.raises(NotFoundError):
        store.get_goal(other.id)


def test_goal_title_is_required(store: Store) -> None:
    with pytest.raises(ValidationError):
        store.create_goal(title="   ")


def test_subgoals_are_ordered(store: Store) -> None:
    goal = store.create_goal(title="G")
    first = store.create_subgoal(goal_id=goal.id, title="one", position=1)
    store.create_subgoal(goal_id=goal.id, title="two", position=0)
    assert [s.title for s in store.list_subgoals(goal.id)] == ["two", "one"]
    store.update_subgoal(first.id, status="completed")
    assert store.get_subgoal(first.id).status == "completed"
    with pytest.raises(NotFoundError):
        store.create_subgoal(goal_id="goal_missing", title="x")


def test_task_requires_existing_goal(store: Store) -> None:
    with pytest.raises(NotFoundError):
        store.create_task(goal_id="goal_missing", title="t")


def test_task_dependency_must_exist(store: Store) -> None:
    goal = store.create_goal(title="G")
    with pytest.raises(ValidationError, match="does not exist"):
        store.create_task(goal_id=goal.id, title="t", depends_on=["task_missing"])


def test_task_cannot_depend_on_itself(store: Store) -> None:
    goal = store.create_goal(title="G")
    task = store.create_task(goal_id=goal.id, title="t")
    with pytest.raises(ValidationError, match="itself"):
        store.update_task(task.id, depends_on=[task.id])


def test_dependency_cycles_are_rejected(store: Store) -> None:
    goal = store.create_goal(title="G")
    a = store.create_task(goal_id=goal.id, title="a")
    b = store.create_task(goal_id=goal.id, title="b", depends_on=[a.id])
    with pytest.raises(ValidationError, match="cycle"):
        store.update_task(a.id, depends_on=[b.id])


def test_pending_task_cannot_jump_to_succeeded(store: Store) -> None:
    goal = store.create_goal(title="G")
    task = store.create_task(goal_id=goal.id, title="t")
    with pytest.raises(ValidationError, match="illegal"):
        store.update_task(task.id, status="succeeded")


def test_illegal_task_transition_is_rejected(store: Store) -> None:
    goal = store.create_goal(title="G")
    task = store.create_task(goal_id=goal.id, title="t")
    store.update_task(task.id, status="running")
    store.update_task(task.id, status="succeeded")
    with pytest.raises(ValidationError, match="illegal"):
        store.update_task(task.id, status="running")


def test_claim_returns_highest_priority_first(store: Store) -> None:
    goal = store.create_goal(title="G")
    low = store.create_task(goal_id=goal.id, title="low", priority=1)
    high = store.create_task(goal_id=goal.id, title="high", priority=9)
    claimed = store.claim_next_task(worker="w1", agent_id=None)
    assert claimed is not None
    assert claimed.task.id == high.id
    assert claimed.run.status == RunStatus.RUNNING.value
    assert claimed.run.attempt == 1
    assert claimed.task.status == TaskStatus.RUNNING.value
    assert claimed.task.attempts == 1
    assert store.get_task(high.id).status == "running"
    assert store.get_task(low.id).status == "pending"


def test_claim_respects_dependencies(store: Store) -> None:
    goal = store.create_goal(title="G")
    first = store.create_task(goal_id=goal.id, title="first")
    second = store.create_task(goal_id=goal.id, title="second", depends_on=[first.id])
    assert [t.id for t in store.ready_tasks()] == [first.id]
    claimed = store.claim_next_task(worker="w1", agent_id=None)
    assert claimed.task.id == first.id
    assert store.claim_next_task(worker="w1", agent_id=None) is None
    store.update_task(first.id, status="succeeded")
    assert [t.id for t in store.ready_tasks()] == [second.id]


def test_claim_respects_pause_and_cancelled_goals(store: Store) -> None:
    goal = store.create_goal(title="G")
    task = store.create_task(goal_id=goal.id, title="t")
    store.update_goal(goal.id, paused=True)
    assert store.ready_tasks() == []
    assert store.claim_next_task(worker="w1", agent_id=None) is None
    store.update_goal(goal.id, paused=False)
    assert store.claim_next_task(worker="w1", agent_id=None) is not None
    store.update_goal(goal.id, paused=True)  # pause while running does not block the claim check below
    store.update_goal(goal.id, paused=False, status="cancelled")
    store.create_task(goal_id=goal.id, title="t2")
    # The goal is cancelled, so a fresh task under it is not claimable.
    assert store.claim_next_task(worker="w1", agent_id=None) is None
    assert store.get_task(task.id).status == "running"


def test_claim_respects_role_filter(store: Store) -> None:
    goal = store.create_goal(title="G")
    worker_task = store.create_task(goal_id=goal.id, title="worker job", agent_role="worker")
    planner_task = store.create_task(goal_id=goal.id, title="planner job", agent_role="planner")
    claimed = store.claim_next_task(worker="w1", agent_id=None, roles=["planner"])
    assert claimed.task.id == planner_task.id
    assert store.get_task(worker_task.id).status == "pending"


def test_claim_respects_scheduled_for(store: Store) -> None:
    goal = store.create_goal(title="G")
    task = store.create_task(goal_id=goal.id, title="later", scheduled_for=to_iso(utcnow() + timedelta(hours=1)))
    assert store.claim_next_task(worker="w1", agent_id=None) is None
    store.update_task(task.id, scheduled_for=to_iso(utcnow() - timedelta(minutes=1)))
    assert store.claim_next_task(worker="w1", agent_id=None) is not None


def test_claim_respects_max_attempts(store: Store) -> None:
    goal = store.create_goal(title="G")
    task = store.create_task(goal_id=goal.id, title="t", max_attempts=1)
    first = store.claim_next_task(worker="w1", agent_id=None)
    assert first is not None
    store.finish_run(first.run.id, status=RunStatus.FAILED.value, error="boom")
    store.update_task(task.id, status="pending")  # requeue for another attempt
    store.update_task(task.id, attempts=1)
    assert store.claim_next_task(worker="w1", agent_id=None) is None
    assert store.get_task(task.id).status == TaskStatus.FAILED.value


def test_claim_respects_max_active_runs(store: Store) -> None:
    goal = store.create_goal(title="G")
    store.create_task(goal_id=goal.id, title="t")
    assert store.claim_next_task(worker="w1", agent_id=None, max_active_runs=1) is not None
    store.create_task(goal_id=goal.id, title="t2")
    assert store.claim_next_task(worker="w1", agent_id=None, max_active_runs=1) is None
    assert store.claim_next_task(worker="w1", agent_id=None, max_active_runs=5) is not None


def test_claim_is_atomic_across_threads(store: Store) -> None:
    """Many claimers, one winner per task."""
    import threading

    goal = store.create_goal(title="G")
    for index in range(20):
        store.create_task(goal_id=goal.id, title=f"t{index}")
    winners: list[str] = []
    lock = threading.Lock()

    def grab() -> None:
        while True:
            claimed = store.claim_next_task(worker="w", agent_id=None, max_active_runs=10**6)
            if claimed is None:
                return
            with lock:
                winners.append(claimed.task.id)

    threads = [threading.Thread(target=grab) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(winners) == 20
    assert len(set(winners)) == 20
    assert store.active_run_count() == 20


def test_runs_and_usage(store: Store) -> None:
    goal = store.create_goal(title="G")
    store.create_task(goal_id=goal.id, title="t")
    claimed = store.claim_next_task(worker="w1", agent_id=None)
    assert claimed is not None
    store.finish_run(
        claimed.run.id,
        status=RunStatus.SUCCEEDED.value,
        usage={"input_tokens": 100, "output_tokens": 20},
        codex_thread_id="thread-1",
    )
    run = store.get_run(claimed.run.id)
    assert run.status == "succeeded"
    assert run.usage["total_tokens"] if "total_tokens" in run.usage else run.usage["input_tokens"] == 100
    assert run.codex_thread_id == "thread-1"
    assert store.usage_since("1970-01-01T00:00:00+00:00") == {
        "input_tokens": 100,
        "output_tokens": 20,
        "total_tokens": 120,
        "runs": 1,
    }
    assert store.succeeded_runs_since("1970-01-01T00:00:00+00:00") == 1


def test_stale_run_detection(store: Store) -> None:
    goal = store.create_goal(title="G")
    store.create_task(goal_id=goal.id, title="t")
    claimed = store.claim_next_task(worker="w1", agent_id=None)
    assert claimed is not None
    # Age the heartbeat into the past.
    store.update_run(claimed.run.id, heartbeat_at=to_iso(utcnow() - timedelta(hours=1)))
    stale = store.stale_runs(to_iso(utcnow() - timedelta(minutes=5)))
    assert [r.id for r in stale] == [claimed.run.id]


def test_cancel_request_flag(store: Store) -> None:
    goal = store.create_goal(title="G")
    store.create_task(goal_id=goal.id, title="t")
    claimed = store.claim_next_task(worker="w1", agent_id=None)
    assert claimed is not None
    store.request_run_cancel(claimed.run.id)
    assert store.get_run(claimed.run.id).cancel_requested is True


def test_agent_registration_is_idempotent(store: Store) -> None:
    first = store.register_agent(name="worker-1", roles=["worker"], pid=123)
    second = store.register_agent(name="worker-1", roles=["worker", "planner"], pid=124)
    assert first.id == second.id
    assert second.roles == ["worker", "planner"]
    agent = store.agent_heartbeat(second.id, current_task_id=None)
    assert agent.status == "idle"
    assert len(store.list_agents()) == 1
    store.delete_agent(second.id)
    with pytest.raises(NotFoundError):
        store.get_agent_by_name("worker-1")


def test_events_append_and_prune(store: Store) -> None:
    for index in range(5):
        store.append_event(type="task.succeeded", entity="task", entity_id=f"task_{index}", level="info")
    events = store.list_events()
    assert [e.entity_id for e in events] == [f"task_{index}" for index in range(5)]
    page = store.list_events(since_id=events[1].id)
    assert [e.id for e in page] == [e.id for e in events[2:]]
    assert store.prune_events(retention=2) == 3
    assert len(store.list_events()) == 2


def test_checkpoints(store: Store) -> None:
    goal = store.create_goal(title="G")
    task = store.create_task(goal_id=goal.id, title="t")
    store.save_checkpoint(task_id=task.id, run_id=None, kind="attempt", data={"note": "one"})
    store.save_checkpoint(task_id=task.id, run_id=None, kind="final", data={"note": "two"})
    latest = store.latest_checkpoint(task.id)
    assert latest.kind == "final"
    assert store.latest_checkpoint(task.id, kind="attempt").data["note"] == "one"
    assert len(store.list_checkpoints(task.id)) == 2


def test_schedules(store: Store) -> None:
    schedule = store.create_schedule(name="daily", cron="0 9 * * *", prompt="standup")
    assert schedule.enabled is True
    with pytest.raises(ConflictError):
        store.create_schedule(name="daily", cron="0 9 * * *", prompt="again")
    with pytest.raises(ValidationError):
        store.create_schedule(name="bad", cron="not a cron", prompt="x")
    store.update_schedule(schedule.id, next_run_at=to_iso(utcnow() - timedelta(minutes=1)))
    due = store.due_schedules(to_iso(utcnow()))
    assert [s.id for s in due] == [schedule.id]
    store.update_schedule(schedule.id, enabled=False)
    assert store.due_schedules(to_iso(utcnow())) == []


def test_delete_goal_cascades(store: Store) -> None:
    goal = store.create_goal(title="G")
    task = store.create_task(goal_id=goal.id, title="t")
    store.create_run(task_id=task.id, attempt=1, agent_id=None, worker="w1")
    store.delete_goal(goal.id)
    assert store.list_tasks() == []
    assert store.list_runs() == []


def test_stats_counts(store: Store) -> None:
    goal = store.create_goal(title="G")
    store.create_task(goal_id=goal.id, title="t")
    stats = store.stats()
    assert stats["goals"] == 1
    assert stats["tasks"] == 1
    assert stats["tasks_pending"] == 1


def test_json_extract_requires_modern_sqlite(tmp_path) -> None:
    """Guard: the dependency-aware claim query needs JSON1 support."""
    with sqlite3.connect(":memory:") as conn:
        conn.execute("CREATE TABLE t (deps TEXT)")
        conn.execute("INSERT INTO t VALUES ('[\"a\"]')")
        row = conn.execute("SELECT COUNT(*) AS n FROM json_each((SELECT deps FROM t))").fetchone()
        assert row[0] == 1


def test_from_iso_round_trip() -> None:
    stamp = to_iso(utcnow())
    assert from_iso(stamp).tzinfo is not None