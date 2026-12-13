"""A plugin example: a ``shell`` executor that runs each task's prompt as a
shell command inside the task workspace.

This is the canonical "extend without touching the core" example: it registers
one executor with the registry the orchestrator hands it. Enable it from
``orchestrator.toml``:

    [plugins]
    paths = ["examples/plugins"]

Security note: a shell executor runs whatever the task says, in whatever
workspace the WorkspaceGuard resolved. Only enable it for workspaces you trust,
and prefer ``codex`` (which is sandboxed by Codex itself) for untrusted input.
"""

from __future__ import annotations

import subprocess
import time
from typing import Any

from codex_orchestrator.executors import (
    SUCCEEDED,
    TIMEOUT,
    CANCELLED,
    ExecutionContext,
    TaskExecutor,
    TaskOutcome,
)


class ShellExecutor(TaskExecutor):
    """Run ``task.prompt`` as a shell command in the task's workspace."""

    name = "shell"
    supports_cancellation = True
    supports_checkpointing = False

    def execute(self, task, run, ctx: ExecutionContext) -> TaskOutcome:
        from pathlib import Path

        from codex_orchestrator.security import redact

        workspace = Path(task.workspace) if task.workspace else Path.cwd()
        timeout = float(task.metadata.get("timeout_seconds", 300))
        ctx.emit("executor.progress", {"executor": self.name, "workspace": str(workspace)})
        started = time.monotonic()
        try:
            completed = subprocess.run(
                task.prompt,
                shell=True,
                cwd=str(workspace),
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return TaskOutcome(status=TIMEOUT, error=f"shell timeout after {timeout}s", retryable=True)
        except OSError as exc:
            return TaskOutcome(status=CANCELLED, error=f"could not start shell: {exc}", retryable=False)
        duration = round(time.monotonic() - started, 3)
        output = (completed.stdout or "") + (completed.stderr or "")
        if completed.returncode != 0:
            return TaskOutcome(
                status=CANCELLED,  # maps to "failed" bookkeeping; the exit code is the truth
                error=f"exit code {completed.returncode}",
                checkpoint={"exit_code": completed.returncode, "duration_seconds": duration},
            )
        return TaskOutcome(
            status=SUCCEEDED,
            output=redact(output)[:8000],
            usage={},
            checkpoint={"exit_code": 0, "duration_seconds": duration},
        )


def register(ctx) -> None:
    """Plugin entry point: hand our executor to the registry."""
    ctx.register_executor(ShellExecutor())
    ctx.log.info("shell executor plugin loaded")