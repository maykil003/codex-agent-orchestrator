"""Task executors: the pluggable backends that actually do the work.

An executor answers one call: run this task, return an outcome. The orchestrator
owns scheduling, retries, heartbeats, and persistence; the executor owns only
execution. Built-ins:

* ``codex`` — the official Codex SDK (default), sandboxed to a per-task
  workspace, resuming from the task's last checkpoint when present.
* ``mock`` — deterministic, offline executor used by tests, examples, and CI.
  Behaviour is driven by ``task.metadata["mock"]``: delay, fail_times,
  output, hang. No network, no credentials, no flakes.

Plugins register additional executors (see ``examples/plugins``) — a shell
executor, an internal API runner, anything — without touching the core.
"""

from __future__ import annotations

import logging
import time
from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from .checkpoint import CheckpointManager
from .codex.client import CodexClient, CodexRunRequest
from .errors import CodexNotAvailableError, ConfigError
from .security import WorkspaceGuard, redact

SUCCEEDED = "succeeded"
FAILED = "failed"
CANCELLED = "cancelled"
TIMEOUT = "timeout"


@dataclass(frozen=True)
class ExecutionContext:
    """Everything an executor may use during one attempt."""

    logger: logging.Logger
    emit: Callable[[str, Mapping[str, Any]], None]
    heartbeat: Callable[[], None]
    is_cancelled: Callable[[], bool]
    store: Any = None


@dataclass
class TaskOutcome:
    """Result of one attempt."""

    status: str
    output: str = ""
    usage: dict[str, int] = field(default_factory=dict)
    checkpoint: dict[str, Any] = field(default_factory=dict)
    error: str | None = None
    #: None = use the policy default (retry until attempts run out);
    #: False = a permanent failure the runner must not retry.
    retryable: bool | None = None
    artifacts: dict[str, Any] = field(default_factory=dict)


class TaskExecutor(ABC):
    """Base class for every executor. ``name`` is the dispatch key."""

    name: str = ""
    supports_cancellation: bool = False
    supports_checkpointing: bool = False

    def setup(self) -> None:  # optional hook
        return None

    def teardown(self) -> None:  # optional hook
        return None

    @abstractmethod
    def execute(self, task, run, ctx: ExecutionContext) -> TaskOutcome:
        """Run one attempt of ``task``. Never raises for task failures."""


class MockExecutor(TaskExecutor):
    """Deterministic offline executor: fails N times then succeeds."""

    name = "mock"
    supports_cancellation = True
    supports_checkpointing = True

    def execute(self, task, run, ctx: ExecutionContext) -> TaskOutcome:
        spec: Mapping[str, Any] = task.metadata.get("mock", {})
        delay = float(spec.get("delay", 0.0))
        fail_times = int(spec.get("fail_times", 0))
        fail_message = str(spec.get("fail_message", "mock failure"))
        output = str(spec.get("output", f"[mock] {task.title} completed"))
        hang = bool(spec.get("hang", False))

        ctx.emit("executor.progress", {"executor": self.name, "attempt": run.attempt, "phase": "start"})
        deadline = time.monotonic() + delay
        while time.monotonic() < deadline or hang:
            ctx.heartbeat()
            if ctx.is_cancelled():
                ctx.emit("executor.cancelled", {"executor": self.name})
                return TaskOutcome(status=CANCELLED, error="cancelled by operator")
            time.sleep(0.01)

        if run.attempt <= fail_times:
            ctx.emit("executor.failed", {"executor": self.name, "attempt": run.attempt})
            # fail_permanent=True means "do not retry this", i.e. retryable=False.
            return TaskOutcome(
                status=FAILED,
                error=fail_message,
                retryable=False if spec.get("fail_permanent") else None,
                checkpoint={"mock_attempt": run.attempt, "mock_failed": True},
            )

        ctx.emit("executor.progress", {"executor": self.name, "attempt": run.attempt, "phase": "finish"})
        return TaskOutcome(
            status=SUCCEEDED,
            output=output,
            usage={"input_tokens": 0, "output_tokens": 0, "total_tokens": 0},
            checkpoint={"mock_attempt": run.attempt, "mock_completed_at": time.time()},
        )


class CodexExecutor(TaskExecutor):
    """Runs tasks through the official Codex SDK."""

    name = "codex"
    supports_cancellation = True
    supports_checkpointing = True

    def __init__(
        self,
        config,
        client: CodexClient,
        checkpoints: CheckpointManager,
        guard: WorkspaceGuard,
        logger: logging.Logger | None = None,
    ) -> None:
        self._config = config  # OrchestratorConfig
        self._client = client
        self._checkpoints = checkpoints
        self._guard = guard
        self._log = logger or logging.getLogger("codex_orchestrator.executor")

    def execute(self, task, run, ctx: ExecutionContext) -> TaskOutcome:
        resume = self._checkpoints.resume_data(task)
        workspace = self._guard.resolve(task.workspace, task.id)
        ctx.emit(
            "executor.progress",
            {
                "executor": self.name,
                "workspace": str(workspace.path),
                "resuming": bool(resume.get("codex_thread_id")),
            },
        )
        request = CodexRunRequest(
            prompt=task.prompt,
            cwd=workspace.path,
            model=task.model or (self._config.codex.model or None),
            sandbox=task.sandbox,
            timeout_seconds=self._config.codex.timeout_seconds,
            resume_thread_id=resume.get("codex_thread_id"),
            extra_args=self._config.codex.extra_args,
        )
        try:
            result = self._client.run(request, should_cancel=ctx.is_cancelled, heartbeat=ctx.heartbeat)
        except CodexNotAvailableError as exc:
            # A missing SDK or a bad binary is a setup problem, not a flaky run.
            return TaskOutcome(status=FAILED, error=str(exc), retryable=False)
        if result.status != SUCCEEDED:
            return TaskOutcome(
                status=result.status,
                error=redact(result.error or "codex turn failed"),
                checkpoint=result.checkpoint,
            )
        return TaskOutcome(
            status=SUCCEEDED,
            output=redact(result.final_response),
            usage=dict(result.usage),
            checkpoint=result.checkpoint,
            artifacts={"workspace": str(workspace.path)},
        )


class ExecutorRegistry:
    """Name -> executor table. Dispatch by name, never by if/else chains."""

    def __init__(self) -> None:
        self._executors: dict[str, TaskExecutor] = {}

    def register(self, executor: TaskExecutor) -> None:
        name = getattr(executor, "name", "")
        if not name:
            raise ConfigError("executor must define a name")
        self._executors[executor.name] = executor

    def get(self, name: str) -> TaskExecutor:
        executor = self._executors.get(name)
        if executor is None:
            known = ", ".join(sorted(self._executors))
            raise ConfigError(f"unknown executor {name!r}; registered: {known or '(none)'}")
        return executor

    def names(self) -> list[str]:
        return sorted(self._executors)

    def has(self, name: str) -> bool:
        return name in self._executors