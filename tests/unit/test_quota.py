"""Quota decisions come from durable usage, not in-process counters."""

from __future__ import annotations

from datetime import timedelta

import pytest

from codex_orchestrator.config import QuotaConfig
from codex_orchestrator.errors import QuotaExceededError
from codex_orchestrator.models import RunStatus
from codex_orchestrator.quota import QuotaManager
from codex_orchestrator.timeutil import to_iso, utcnow


def _usage(store, task_id, *, input_tokens: int, output_tokens: int) -> None:
    run = store.create_run(task_id=task_id, attempt=1, agent_id=None, worker="w")
    store.finish_run(
        run.id,
        status=RunStatus.SUCCEEDED.value,
        usage={"input_tokens": input_tokens, "output_tokens": output_tokens},
    )


def test_concurrency_ceiling_blocks(store) -> None:
    goal = store.create_goal(title="G")
    task = store.create_task(goal_id=goal.id, title="t")
    manager = QuotaManager(store, QuotaConfig(max_concurrent_tasks=1))
    store.create_run(task_id=task.id, attempt=1, agent_id=None, worker="w")
    decision = manager.can_start()
    assert not decision.allowed
    assert "max_concurrent_tasks" in decision.reason
    with pytest.raises(QuotaExceededError):
        manager.require()
    store.finish_run(store.list_runs()[0].id, status=RunStatus.SUCCEEDED.value)
    assert manager.can_start().allowed


def test_token_budget_blocks_after_window_usage(store) -> None:
    goal = store.create_goal(title="G")
    for index in range(2):
        task = store.create_task(goal_id=goal.id, title=f"t{index}")
        _usage(store, task.id, input_tokens=400, output_tokens=100)
    manager = QuotaManager(store, QuotaConfig(max_tokens_per_hour=900))
    assert not manager.can_start().allowed
    # A run finished outside the one-hour window must not count.
    run = store.list_runs()[0]
    store.update_run(run.id, finished_at=to_iso(utcnow() - timedelta(hours=2)))
    assert manager.can_start().allowed


def test_task_rate_ceiling(store) -> None:
    goal = store.create_goal(title="G")
    task = store.create_task(goal_id=goal.id, title="t")
    _usage(store, task.id, input_tokens=0, output_tokens=0)
    manager = QuotaManager(store, QuotaConfig(max_tasks_per_hour=1))
    assert not manager.can_start().allowed
    snapshot = manager.snapshot()
    assert snapshot["succeeded_last_hour"] == 1
    assert snapshot["active_runs"] == 0