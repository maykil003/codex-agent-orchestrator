"""Executor contracts: the mock backend, cancellation, and the registry."""

from __future__ import annotations

import threading
import time

import pytest

from codex_orchestrator.errors import ConfigError
from codex_orchestrator.executors import (
    CANCELLED,
    FAILED,
    SUCCEEDED,
    ExecutionContext,
    ExecutorRegistry,
    MockExecutor,
)


def _ctx(store=None, cancel_after: float | None = None) -> ExecutionContext:
    state = {"cancelled": False}
    if cancel_after is not None:
        def trip() -> None:
            state["cancelled"] = True

        threading.Timer(cancel_after, trip).start()
    return ExecutionContext(
        logger=__import__("logging").getLogger("test"),
        emit=lambda type, payload: None,
        heartbeat=lambda: None,
        is_cancelled=lambda: state["cancelled"],
        store=store,
    )


def _task(store, **metadata):
    goal = store.create_goal(title="G")
    task = store.create_task(goal_id=goal.id, title="t", prompt="p", executor="mock", metadata=metadata)
    return store.get_task(task.id)


def _run(store, task_id, attempt=1):
    return store.create_run(task_id=task_id, attempt=attempt, agent_id=None, worker="test")


def test_mock_succeeds_with_configured_output(store) -> None:
    task = _task(store, mock={"output": "done!", "delay": 0.01})
    run = _run(store, task.id)
    outcome = MockExecutor().execute(task, run, _ctx(store))
    assert outcome.status == SUCCEEDED
    assert outcome.output == "done!"


def test_mock_fails_first_n_attempts(store) -> None:
    task = _task(store, mock={"fail_times": 2, "fail_message": "nope", "delay": 0.0})
    for attempt in (1, 2):
        outcome = MockExecutor().execute(task, _run(store, task.id, attempt), _ctx(store))
        assert outcome.status == FAILED
        assert outcome.error == "nope"
        assert outcome.retryable is None
    outcome = MockExecutor().execute(task, _run(store, task.id, 3), _ctx(store))
    assert outcome.status == SUCCEEDED


def test_mock_permanent_failure_is_not_retryable(store) -> None:
    task = _task(store, mock={"fail_times": 5, "fail_permanent": True})
    outcome = MockExecutor().execute(task, _run(store, task.id, 1), _ctx(store))
    assert outcome.status == FAILED
    assert outcome.retryable is False


def test_mock_cancels_a_hanging_task(store) -> None:
    task = _task(store, mock={"hang": True})
    ctx = _ctx(store, cancel_after=0.15)
    started = time.monotonic()
    outcome = MockExecutor().execute(task, _run(store, task.id), ctx)
    assert outcome.status == CANCELLED
    assert time.monotonic() - started < 5.0


def test_registry_dispatch(store) -> None:
    registry = ExecutorRegistry()
    registry.register(MockExecutor())
    assert registry.names() == ["mock"]
    assert isinstance(registry.get("mock"), MockExecutor)
    with pytest.raises(ConfigError, match="unknown executor"):
        registry.get("nope")
def test_registry_rejects_nameless_executor() -> None:
    class Nameless(MockExecutor):
        name = ""

    registry = ExecutorRegistry()
    with pytest.raises(ConfigError):
        registry.register(Nameless())