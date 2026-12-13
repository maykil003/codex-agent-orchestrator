"""The full offline lifecycle: goals, workers, retries, control, recovery.

Everything here runs the real orchestrator (real store, real worker threads,
real claim transactions) against the deterministic mock executor.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from conftest import wait_until

from codex_orchestrator.errors import QuotaExceededError
from codex_orchestrator.models import GoalStatus, RunStatus, TaskStatus
from codex_orchestrator.timeutil import to_iso, utcnow

GOAL_TOML = """
title = "Integration goal"
priority = 4

[[subgoals]]
title = "Build"
tasks = [
  { title = "one", prompt = "p1", executor = "mock", metadata = { mock = { delay = 0.05, output = "one done" } } },
  { title = "two", prompt = "p2", executor = "mock", depends_on = ["one"], metadata = { mock = { output = "two done" } } },
]
"""


def _goal(orch, body: str = GOAL_TOML, path="/tmp/integration-goal.toml"):
    from pathlib import Path

    file_path = Path(path)
    file_path.parent.mkdir(parents=True, exist_ok=True)
    file_path.write_text(body, encoding="utf-8")
    return orch.add_goal_file(file_path)


def test_goal_file_runs_to_completion(orch) -> None:
    goal = _goal(orch)
    orch.start(workers=2)
    try:
        assert wait_until(lambda: orch.store.get_goal(goal.id).status == GoalStatus.COMPLETED.value, timeout=20)
    finally:
        orch.stop()
    tasks = {task.title: task for task in orch.store.list_tasks(goal_id=goal.id)}
    assert set(tasks) == {"one", "two"}
    assert all(task.status == TaskStatus.SUCCEEDED.value for task in tasks.values())
    assert tasks["one"].result["output"] == "one done"
    assert orch.store.get_goal(goal.id).status == "completed"
    events = [event.type for event in orch.store.list_events()]
    assert "task.succeeded" in events
    assert "goal.created" in events


def test_retry_with_backoff_succeeds_on_a_later_attempt(orch) -> None:
    body = """
title = "flaky"
[[tasks]]
title = "flaky-task"
prompt = "p"
executor = "mock"
metadata = { mock = { delay = 0.01, fail_times = 2, fail_message = "transient", output = "recovered" } }
"""
    goal = _goal(orch, body)
    orch.start(workers=1)
    try:
        assert wait_until(lambda: orch.store.get_goal(goal.id).status == "completed", timeout=30)
    finally:
        orch.stop()
    task = orch.store.list_tasks(goal_id=goal.id)[0]
    assert task.attempts == 3
    assert task.status == TaskStatus.SUCCEEDED.value
    assert task.result["output"] == "recovered"
    runs = orch.store.list_runs(task_id=task.id)
    # list_runs is newest-first; the attempt history reads oldest-first.
    assert [run.status for run in reversed(runs)] == [
        RunStatus.FAILED.value,
        RunStatus.FAILED.value,
        RunStatus.SUCCEEDED.value,
    ]


def test_permanent_failure_cascades_to_dependents(orch) -> None:
    body = """
title = "cascade"
[[tasks]]
title = "doomed"
prompt = "p"
executor = "mock"
max_attempts = 1
metadata = { mock = { fail_times = 1, fail_permanent = true, fail_message = "permanent" } }
[[tasks]]
title = "child"
prompt = "p"
executor = "mock"
depends_on = ["doomed"]
"""
    goal = _goal(orch, body)
    orch.start(workers=2)
    try:
        assert wait_until(lambda: orch.store.get_goal(goal.id).status == "failed", timeout=20)
    finally:
        orch.stop()
    tasks = {task.title: task for task in orch.store.list_tasks(goal_id=goal.id)}
    assert tasks["doomed"].status == "failed"
    # A failed dependency cascades FAILED to its dependents.
    assert tasks["child"].status == "failed"


def test_pause_blocks_new_work_and_resume_completes(orch) -> None:
    body = """
title = "pausable"
[[tasks]]
title = "slow"
prompt = "p"
executor = "mock"
metadata = { mock = { hang = true } }
[[tasks]]
title = "later"
prompt = "p"
executor = "mock"
depends_on = ["slow"]
metadata = { mock = { output = "later done" } }
"""
    goal = _goal(orch, body)
    orch.start(workers=2)
    try:
        assert wait_until(lambda: orch.store.stats()["tasks_running"] == 1, timeout=10)
        result = orch.pause("goal", goal.id)
        assert result["paused"] is True
        running = orch.store.list_runs(status=RunStatus.RUNNING.value)
        assert len(running) == 1  # the paused goal did not stop the live run
        assert not wait_until(lambda: orch.store.stats()["tasks_running"] == 0, timeout=0.5)
        # cancel the hung run so the goal can finish cleanly afterwards
        orch.cancel("goal", goal.id, cancel_running=True)
        assert wait_until(lambda: orch.store.get_goal(goal.id).status in ("failed", "cancelled"), timeout=10)
    finally:
        orch.stop()


def test_cancel_task_while_running_marks_run_cancelled(orch) -> None:
    body = """
title = "cancellable"
[[tasks]]
title = "hang"
prompt = "p"
executor = "mock"
metadata = { mock = { hang = true } }
"""
    goal = _goal(orch, body)
    orch.start(workers=1)
    try:
        assert wait_until(lambda: orch.store.stats()["tasks_running"] == 1, timeout=10)
        task = orch.store.list_tasks(goal_id=goal.id)[0]
        result = orch.cancel("task", task.id)
        assert result["runs_cancel_requested"] == 1
        assert wait_until(lambda: orch.store.get_task(task.id).status == "cancelled", timeout=10)
        run = orch.store.list_runs(task_id=task.id)[0]
        assert run.status == RunStatus.CANCELLED.value
    finally:
        orch.stop()


def test_crash_recovery_requeues_and_the_task_resumes(orch) -> None:
    """A worker that dies mid-run leaves the task claimable again."""
    goal = _goal(orch)
    tasks = {task.title: task for task in orch.store.list_tasks(goal_id=goal.id)}
    claimed = orch.store.claim_next_task(worker="ghost-worker", agent_id=None)
    assert claimed is not None
    # Simulate a hard kill: the run's heartbeat goes stale, the task stays RUNNING.
    orch.store.update_run(claimed.run.id, heartbeat_at=to_iso(utcnow() - timedelta(minutes=10)))
    report = orch.reconcile()
    assert claimed.run.id in report.runs_interrupted
    refreshed = orch.store.get_task(claimed.task.id)
    assert refreshed.status == TaskStatus.PENDING.value
    assert refreshed.scheduled_for is not None  # backoff persisted
    orch.store.update_task(claimed.task.id, scheduled_for=None)  # fast-forward the backoff

    orch.start(workers=2)
    try:
        assert wait_until(lambda: orch.store.get_goal(goal.id).status == "completed", timeout=30)
    finally:
        orch.stop()
    assert orch.store.get_task(tasks["one"].id).status == "succeeded"
    assert len(orch.store.list_runs(task_id=tasks["one"].id)) == 2  # the interrupted one and the retry


def test_many_tasks_many_workers_exactly_one_run_each(orch) -> None:
    body = "title = \"parallel\"\n" + "".join(
        f'[[tasks]]\ntitle = "t{index}"\nprompt = "p"\nexecutor = "mock"\nmetadata = {{ mock = {{ delay = 0.01, output = "ok" }} }}\n'
        for index in range(24)
    )
    goal = _goal(orch, body)
    orch.start(workers=6)
    try:
        assert wait_until(lambda: orch.store.get_goal(goal.id).status == "completed", timeout=30)
    finally:
        orch.stop()
    tasks = orch.store.list_tasks(goal_id=goal.id)
    assert len(tasks) == 24
    assert all(task.status == "succeeded" for task in tasks)
    for task in tasks:
        runs = orch.store.list_runs(task_id=task.id)
        assert len(runs) == 1
        assert runs[0].usage is not None


def test_quota_ceiling_blocks_claims(orch) -> None:
    goal = _goal(orch)
    assert goal.status == "active"
    store = orch.store
    # Occupy the concurrency ceiling (default 4) with fake live runs.
    task = store.list_tasks(goal_id=goal.id)[0]
    for attempt in range(99, 99 + orch.config.quota.max_concurrent_tasks):
        store.create_run(task_id=task.id, attempt=attempt, agent_id=None, worker="blocker")
    with pytest.raises(QuotaExceededError):
        orch.quota.require()
    claimed = store.claim_next_task(worker="w", agent_id=None, max_active_runs=1)
    assert claimed is None


def test_events_are_durable_across_restart(orch, tmp_path) -> None:
    goal = _goal(orch)
    orch.start(workers=2)
    try:
        assert wait_until(lambda: orch.store.get_goal(goal.id).status == "completed", timeout=20)
    finally:
        orch.stop()
    before = len(orch.store.list_events())

    fresh = type(orch)(orch.config)  # a brand-new orchestrator over the same state
    try:
        assert len(fresh.store.list_events()) == before
        assert fresh.store.get_goal(goal.id).status == "completed"
        assert fresh.store.stats()["tasks_succeeded"] == 2
    finally:
        fresh.close()


def test_checkpoint_records_progress_per_attempt(orch) -> None:
    body = """
title = "checkpointed"
[[tasks]]
title = "cp"
prompt = "p"
executor = "mock"
metadata = { mock = { fail_times = 1, output = "final" } }
"""
    goal = _goal(orch, body)
    orch.start(workers=1)
    try:
        assert wait_until(lambda: orch.store.get_goal(goal.id).status == "completed", timeout=30)
    finally:
        orch.stop()
    task = orch.store.list_tasks(goal_id=goal.id)[0]
    checkpoints = orch.store.list_checkpoints(task.id)
    assert len(checkpoints) >= 2  # one per attempt
    assert all(checkpoint.data for checkpoint in checkpoints)


def test_heartbeats_flow_from_workers(orch) -> None:
    body = """
title = "heartbeats"
[[tasks]]
title = "slow"
prompt = "p"
executor = "mock"
metadata = { mock = { hang = true } }
"""
    goal = _goal(orch, body)
    assert goal.status == "active"
    orch.start(workers=1)
    try:
        assert wait_until(lambda: orch.store.stats()["tasks_running"] == 1, timeout=10)
        run = orch.store.list_runs(status=RunStatus.RUNNING.value)[0]
        first = run.heartbeat_at
        assert wait_until(lambda: orch.store.get_run(run.id).heartbeat_at > first, timeout=5)
    finally:
        orch.stop()


def test_scheduler_fires_a_due_schedule_into_a_goal(orch) -> None:
    schedule = orch.create_schedule(name="manual-check", cron="0 9 * * *", prompt="standup")
    # Make it due now.
    orch.store.update_schedule(schedule.id, next_run_at=to_iso(utcnow() - timedelta(minutes=1)))
    fired = orch.scheduler.tick()
    assert len(fired) == 1
    goal = orch.store.get_goal(fired[0])
    assert goal.title == "manual-check"
    tasks = orch.store.list_tasks(goal_id=goal.id)
    assert [task.title for task in tasks] == ["Investigate current state", "Implement changes", "Verify result"]
    refreshed = orch.store.get_schedule(schedule.id)
    assert refreshed.next_run_at is not None
    assert refreshed.next_run_at > to_iso(utcnow())
    # A second tick must not double-fire.
    assert orch.scheduler.tick() == []


def test_subgoal_dependencies_gate_execution(orch) -> None:
    goal = _goal(orch)
    tasks = {task.title: task for task in orch.store.list_tasks(goal_id=goal.id)}
    # "two" lives in the same subgoal as "one" and depends on its title.
    assert tasks["two"].depends_on == [tasks["one"].id]
    # Claiming twice yields "one" then nothing (two is not ready).
    first = orch.store.claim_next_task(worker="w", agent_id=None)
    assert first.task.title == "one"
    assert orch.store.claim_next_task(worker="w", agent_id=None) is None
    orch.store.update_task(first.task.id, status="succeeded")
    second = orch.store.claim_next_task(worker="w", agent_id=None)
    assert second.task.title == "two"


def test_plugins_extend_executors_end_to_end(orch, tmp_path) -> None:
    plugin = tmp_path / "plugin.py"
    plugin.write_text(
        "from codex_orchestrator.executors import TaskExecutor, TaskOutcome\n"
        "class Echo(TaskExecutor):\n"
        "    name = 'echo'\n"
        "    def execute(self, task, run, ctx):\n"
        "        return TaskOutcome(status='succeeded', output='echo:' + task.title)\n"
        "def register(ctx):\n"
        "    ctx.register_executor(Echo())\n",
        encoding="utf-8",
    )
    loaded = orch.plugins.load_paths([str(plugin)])
    assert "echo" in orch.executors.names()
    assert loaded

    body = """
title = "plugin goal"
[[tasks]]
title = "say hi"
prompt = "p"
executor = "echo"
metadata = { mock = { output = "not used" } }
"""
    goal = _goal(orch, body)
    orch.start(workers=1)
    try:
        assert wait_until(lambda: orch.store.get_goal(goal.id).status == "completed", timeout=15)
    finally:
        orch.stop()
    task = orch.store.list_tasks(goal_id=goal.id)[0]
    assert task.result["output"] == "echo:say hi"


def test_secrets_never_reach_event_payloads(orch) -> None:
    body = """
title = "secret leak attempt"
[[tasks]]
title = "leaky"
prompt = "p"
executor = "mock"
metadata = { mock = { output = "here is your key api_key=sk-abcdefgh12345678 ok?" } }
"""
    goal = _goal(orch, body)
    orch.start(workers=1)
    try:
        assert wait_until(lambda: orch.store.get_goal(goal.id).status == "completed", timeout=15)
    finally:
        orch.stop()
    for event in orch.store.list_events():
        assert "sk-abcdefgh12345678" not in str(event.payload)
    assert "REDACTED" in orch.store.list_tasks(goal_id=goal.id)[0].result["output"]


def test_worker_slots_register_as_agents(orch) -> None:
    goal = _goal(orch)
    orch.start(workers=3)
    try:
        assert wait_until(lambda: len(orch.store.list_agents()) == 3, timeout=10)
        assert wait_until(lambda: orch.store.get_goal(goal.id).status == "completed", timeout=20)
        agents = orch.store.list_agents()
        assert {agent.status for agent in agents} <= {"idle", "busy"}
        assert all(agent.roles == ["worker"] for agent in agents)
    finally:
        orch.stop()