"""Domain model: statuses, entities, and the legal transitions between them.

Every entity maps 1:1 to a SQLite row; ``from_row`` classmethods accept plain
``sqlite3.Row`` objects so no ORM is required.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any


class GoalStatus(StrEnum):
    ACTIVE = "active"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class SubgoalStatus(StrEnum):
    PENDING = "pending"
    ACTIVE = "active"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class TaskStatus(StrEnum):
    PENDING = "pending"
    READY = "ready"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


class RunStatus(StrEnum):
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"
    INTERRUPTED = "interrupted"
    TIMEOUT = "timeout"


class AgentStatus(StrEnum):
    IDLE = "idle"
    BUSY = "busy"
    PAUSED = "paused"
    OFFLINE = "offline"


class EventLevel(StrEnum):
    DEBUG = "debug"
    INFO = "info"
    WARNING = "warning"
    ERROR = "error"


#: Statuses a task may legally move into from each status.
TASK_TRANSITIONS: Mapping[TaskStatus, frozenset[TaskStatus]] = {
    TaskStatus.PENDING: frozenset(
        {TaskStatus.READY, TaskStatus.RUNNING, TaskStatus.CANCELLED, TaskStatus.PENDING, TaskStatus.FAILED}
    ),
    TaskStatus.READY: frozenset(
        {TaskStatus.RUNNING, TaskStatus.CANCELLED, TaskStatus.READY, TaskStatus.FAILED}
    ),
    TaskStatus.RUNNING: frozenset(
        {TaskStatus.SUCCEEDED, TaskStatus.FAILED, TaskStatus.CANCELLED, TaskStatus.PENDING, TaskStatus.READY}
    ),
    TaskStatus.SUCCEEDED: frozenset(),
    TaskStatus.FAILED: frozenset({TaskStatus.PENDING, TaskStatus.READY, TaskStatus.CANCELLED}),
    TaskStatus.CANCELLED: frozenset({TaskStatus.PENDING}),
}


def task_transition_allowed(current: str, new: str) -> bool:
    """True when moving a task from ``current`` to ``new`` is legal."""
    try:
        return TaskStatus(new) in TASK_TRANSITIONS[TaskStatus(current)]
    except (KeyError, ValueError):
        return False


def _json_dict(value: Any) -> dict[str, Any]:
    return dict(value) if value else {}


def _json_list(value: Any) -> list[str]:
    return list(value) if value else []


@dataclass
class Goal:
    id: str
    title: str
    description: str = ""
    status: str = GoalStatus.ACTIVE.value
    priority: int = 0
    paused: bool = False
    workspace: str | None = None
    deadline: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    created_at: str = ""
    updated_at: str = ""

    @classmethod
    def from_row(cls, row: Mapping[str, Any]) -> Goal:
        import json

        return cls(
            id=row["id"],
            title=row["title"],
            description=row["description"] or "",
            status=row["status"],
            priority=row["priority"],
            paused=bool(row["paused"]),
            workspace=row["workspace"],
            deadline=row["deadline"],
            metadata=json.loads(row["metadata"] or "{}"),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )


@dataclass
class Subgoal:
    id: str
    goal_id: str
    title: str
    description: str = ""
    status: str = SubgoalStatus.PENDING.value
    priority: int = 0
    position: int = 0
    paused: bool = False
    depends_on: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)
    created_at: str = ""
    updated_at: str = ""

    @classmethod
    def from_row(cls, row: Mapping[str, Any]) -> Subgoal:
        import json

        return cls(
            id=row["id"],
            goal_id=row["goal_id"],
            title=row["title"],
            description=row["description"] or "",
            status=row["status"],
            priority=row["priority"],
            position=row["position"],
            paused=bool(row["paused"]),
            depends_on=json.loads(row["depends_on"] or "[]"),
            metadata=json.loads(row["metadata"] or "{}"),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )


@dataclass
class Task:
    id: str
    goal_id: str
    subgoal_id: str | None
    title: str
    prompt: str = ""
    status: str = TaskStatus.PENDING.value
    priority: int = 0
    attempts: int = 0
    max_attempts: int = 5
    paused: bool = False
    executor: str = "codex"
    agent_role: str = "worker"
    workspace: str | None = None
    model: str | None = None
    sandbox: str = "workspace-write"
    scheduled_for: str | None = None
    depends_on: list[str] = field(default_factory=list)
    last_error: str | None = None
    result: dict[str, Any] = field(default_factory=dict)
    metadata: dict[str, Any] = field(default_factory=dict)
    created_at: str = ""
    updated_at: str = ""

    @classmethod
    def from_row(cls, row: Mapping[str, Any]) -> Task:
        import json

        return cls(
            id=row["id"],
            goal_id=row["goal_id"],
            subgoal_id=row["subgoal_id"],
            title=row["title"],
            prompt=row["prompt"] or "",
            status=row["status"],
            priority=row["priority"],
            attempts=row["attempts"],
            max_attempts=row["max_attempts"],
            paused=bool(row["paused"]),
            executor=row["executor"],
            agent_role=row["agent_role"],
            workspace=row["workspace"],
            model=row["model"],
            sandbox=row["sandbox"],
            scheduled_for=row["scheduled_for"],
            depends_on=json.loads(row["depends_on"] or "[]"),
            last_error=row["last_error"],
            result=json.loads(row["result"] or "{}"),
            metadata=json.loads(row["metadata"] or "{}"),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )


@dataclass
class TaskRun:
    id: str
    task_id: str
    attempt: int
    status: str = RunStatus.RUNNING.value
    agent_id: str | None = None
    worker: str | None = None
    codex_thread_id: str | None = None
    cancel_requested: bool = False
    usage: dict[str, Any] = field(default_factory=dict)
    error: str | None = None
    log_excerpt: str | None = None
    started_at: str = ""
    finished_at: str | None = None
    heartbeat_at: str = ""

    @classmethod
    def from_row(cls, row: Mapping[str, Any]) -> TaskRun:
        import json

        return cls(
            id=row["id"],
            task_id=row["task_id"],
            attempt=row["attempt"],
            status=row["status"],
            agent_id=row["agent_id"],
            worker=row["worker"],
            codex_thread_id=row["codex_thread_id"],
            cancel_requested=bool(row["cancel_requested"]),
            usage=json.loads(row["usage"] or "{}"),
            error=row["error"],
            log_excerpt=row["log_excerpt"],
            started_at=row["started_at"],
            finished_at=row["finished_at"],
            heartbeat_at=row["heartbeat_at"],
        )


@dataclass
class AgentRecord:
    id: str
    name: str
    roles: list[str] = field(default_factory=list)
    status: str = AgentStatus.IDLE.value
    pid: int | None = None
    capacity: int = 1
    config: dict[str, Any] = field(default_factory=dict)
    current_task_id: str | None = None
    delegated_by: str | None = None
    last_heartbeat: str = ""
    created_at: str = ""
    updated_at: str = ""

    @classmethod
    def from_row(cls, row: Mapping[str, Any]) -> AgentRecord:
        import json

        return cls(
            id=row["id"],
            name=row["name"],
            roles=json.loads(row["roles"] or "[]"),
            status=row["status"],
            pid=row["pid"],
            capacity=row["capacity"],
            config=json.loads(row["config"] or "{}"),
            current_task_id=row["current_task_id"],
            delegated_by=row["delegated_by"],
            last_heartbeat=row["last_heartbeat"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )


@dataclass
class EventRecord:
    id: int
    ts: str
    type: str
    entity: str
    entity_id: str | None
    level: str
    payload: dict[str, Any]

    @classmethod
    def from_row(cls, row: Mapping[str, Any]) -> EventRecord:
        import json

        return cls(
            id=row["id"],
            ts=row["ts"],
            type=row["type"],
            entity=row["entity"],
            entity_id=row["entity_id"],
            level=row["level"],
            payload=json.loads(row["payload"] or "{}"),
        )


@dataclass
class Checkpoint:
    id: str
    task_id: str
    run_id: str | None
    kind: str
    data: dict[str, Any]
    created_at: str

    @classmethod
    def from_row(cls, row: Mapping[str, Any]) -> Checkpoint:
        import json

        return cls(
            id=row["id"],
            task_id=row["task_id"],
            run_id=row["run_id"],
            kind=row["kind"],
            data=json.loads(row["data"] or "{}"),
            created_at=row["created_at"],
        )


@dataclass
class Schedule:
    id: str
    name: str
    cron: str
    prompt: str
    goal_template: dict[str, Any] = field(default_factory=dict)
    enabled: bool = True
    last_run_at: str | None = None
    next_run_at: str | None = None
    created_at: str = ""
    updated_at: str = ""

    @classmethod
    def from_row(cls, row: Mapping[str, Any]) -> Schedule:
        import json

        return cls(
            id=row["id"],
            name=row["name"],
            cron=row["cron"],
            prompt=row["prompt"],
            goal_template=json.loads(row["goal_template"] or "{}"),
            enabled=bool(row["enabled"]),
            last_run_at=row["last_run_at"],
            next_run_at=row["next_run_at"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )