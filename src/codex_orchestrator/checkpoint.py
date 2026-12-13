"""Checkpoints: the durable record that lets a task resume where it stopped.

A checkpoint carries whatever the executor needs to continue: the Codex thread
id, the artifact paths produced so far, and free-form progress notes. The
checkpoint is written by the runner after every attempt, so an interrupted or
failed task resumes from its last checkpoint instead of starting over.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .models import Task

#: Checkpoint kinds, kept small and explicit.
ATTEMPT = "attempt"
THREAD = "codex-thread"
ARTIFACTS = "artifacts"


class CheckpointManager:
    """Read/write task checkpoints and assemble resume instructions."""

    def __init__(self, store, event_bus=None) -> None:
        self._store = store
        self._events = event_bus

    def save(self, *, task_id: str, run_id: str | None, kind: str, data: Mapping[str, Any]):
        checkpoint = self._store.save_checkpoint(task_id=task_id, run_id=run_id, kind=kind, data=data)
        if self._events is not None:
            self._events.publish(
                "checkpoint.saved", "task", entity_id=task_id, payload={"kind": kind, "checkpoint_id": checkpoint.id}
            )
        return checkpoint

    def latest(self, task_id: str, *, kind: str | None = None):
        return self._store.latest_checkpoint(task_id, kind=kind)

    def resume_data(self, task: Task) -> dict[str, Any]:
        """Everything an executor needs to resume ``task``.

        The most recent checkpoint of each kind wins: a thread checkpoint and an
        artifacts checkpoint made seconds apart both survive.
        """
        data: dict[str, Any] = {}
        for kind in (THREAD, ARTIFACTS, ATTEMPT):
            checkpoint = self._store.latest_checkpoint(task.id, kind=kind)
            if checkpoint is not None:
                data.update(checkpoint.data)
        if data:
            data["resumed_from_checkpoint"] = True
        return data