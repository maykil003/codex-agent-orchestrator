"""Goals, subgoals, and task specs: declarative goal files and state rollup.

A goal file is TOML (stdlib ``tomllib``; no extra dependency) describing a goal,
its subgoals, and the tasks inside them. Dependencies are written against task
*titles* and resolved to ids on load, which keeps hand-authored files readable
and stable across re-imports.
"""

from __future__ import annotations

import tomllib
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .errors import ValidationError
from .models import Goal, GoalStatus, Subgoal, TaskStatus


@dataclass(frozen=True)
class TaskSpec:
    title: str
    prompt: str = ""
    depends_on: tuple[str, ...] = ()
    executor: str = "codex"
    agent_role: str = "worker"
    priority: int = 0
    max_attempts: int = 5
    model: str | None = None
    sandbox: str = "workspace-write"
    workspace: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class SubgoalSpec:
    title: str
    description: str = ""
    depends_on: tuple[str, ...] = ()
    tasks: tuple[TaskSpec, ...] = ()


@dataclass(frozen=True)
class GoalSpec:
    title: str
    description: str = ""
    priority: int = 0
    workspace: str | None = None
    subgoals: tuple[SubgoalSpec, ...] = ()
    tasks: tuple[TaskSpec, ...] = ()
    metadata: dict[str, Any] = field(default_factory=dict)


def _task_spec(raw: Mapping[str, Any], where: str) -> TaskSpec:
    title = str(raw.get("title", "")).strip()
    if not title:
        raise ValidationError(f"{where}: task needs a title")
    return TaskSpec(
        title=title,
        prompt=str(raw.get("prompt", "")),
        depends_on=tuple(str(dep) for dep in raw.get("depends_on", []) or []),
        executor=str(raw.get("executor", "codex")),
        agent_role=str(raw.get("agent_role", "worker")),
        priority=int(raw.get("priority", 0)),
        max_attempts=int(raw.get("max_attempts", 5)),
        model=raw.get("model"),
        sandbox=str(raw.get("sandbox", "workspace-write")),
        workspace=raw.get("workspace"),
        metadata=dict(raw.get("metadata", {}) or {}),
    )


def parse_goal_spec(data: Mapping[str, Any]) -> GoalSpec:
    """Build a GoalSpec from parsed TOML (single source for files and templates)."""
    title = str(data.get("title", "")).strip()
    if not title:
        raise ValidationError("goal spec needs a title")
    subgoals: list[SubgoalSpec] = []
    for index, raw in enumerate(data.get("subgoals", []) or []):
        where = f"subgoals[{index}]"
        sub_title = str(raw.get("title", "")).strip()
        if not sub_title:
            raise ValidationError(f"{where}: subgoal needs a title")
        subgoals.append(
            SubgoalSpec(
                title=sub_title,
                description=str(raw.get("description", "")),
                depends_on=tuple(str(dep) for dep in raw.get("depends_on", []) or []),
                tasks=tuple(_task_spec(task, f"{where}.tasks") for task in raw.get("tasks", []) or []),
            )
        )
    tasks = tuple(_task_spec(task, "tasks") for task in data.get("tasks", []) or [])
    return GoalSpec(
        title=title,
        description=str(data.get("description", "")),
        priority=int(data.get("priority", 0)),
        workspace=data.get("workspace"),
        subgoals=tuple(subgoals),
        tasks=tasks,
        metadata=dict(data.get("metadata", {}) or {}),
    )


def load_goal_spec(path: str | Path) -> GoalSpec:
    """Parse a TOML goal file."""
    path = Path(path)
    if not path.is_file():
        raise ValidationError(f"goal file not found: {path}")
    with open(path, "rb") as handle:
        data = tomllib.load(handle)
    return parse_goal_spec(data)


def create_goal_from_spec(store, spec: GoalSpec) -> Goal:
    """Materialize a spec: one goal, its subgoals, and all tasks.

    Task dependencies are collected per goal (titles are unique inside a goal)
    and resolved after every task exists, so ordering in the file is free.
    """
    goal = store.create_goal(
        title=spec.title,
        description=spec.description,
        priority=spec.priority,
        workspace=spec.workspace,
        metadata=spec.metadata,
    )
    title_to_id: dict[str, str] = {}
    pending: list[tuple[TaskSpec, str | None, Iterable[str]]] = []

    def register(specs: Iterable[TaskSpec], subgoal_id: str | None) -> None:
        for task_spec in specs:
            for dep in task_spec.depends_on:
                if dep == task_spec.title:
                    raise ValidationError(f"task {task_spec.title!r} cannot depend on itself")
            task = store.create_task(
                goal_id=goal.id,
                subgoal_id=subgoal_id,
                title=task_spec.title,
                prompt=task_spec.prompt,
                executor=task_spec.executor,
                agent_role=task_spec.agent_role,
                priority=task_spec.priority,
                max_attempts=task_spec.max_attempts,
                model=task_spec.model,
                sandbox=task_spec.sandbox,
                workspace=task_spec.workspace,
                metadata=task_spec.metadata,
            )
            title_to_id[task_spec.title] = task.id
            pending.append((task_spec, subgoal_id, task_spec.depends_on))

    register(spec.tasks, None)
    subgoal_tasks: dict[str, list[str]] = {}
    for position, subgoal_spec in enumerate(spec.subgoals):
        subgoal = store.create_subgoal(
            goal_id=goal.id,
            title=subgoal_spec.title,
            description=subgoal_spec.description,
            priority=spec.priority,
            position=position,
        )
        before = len(pending)
        register(subgoal_spec.tasks, subgoal.id)
        subgoal_tasks[subgoal_spec.title] = [title_to_id[spec_.title] for spec_, _sg, _deps in pending[before:]]

    # A subgoal-level dependency gates the subgoal's whole task set.
    for subgoal_spec in spec.subgoals:
        own_ids = subgoal_tasks.get(subgoal_spec.title, [])
        cross = [dep_id for dep in subgoal_spec.depends_on for dep_id in subgoal_tasks.get(dep, [])]
        for task_id in own_ids:
            current = store.get_task(task_id)
            merged = list(dict.fromkeys(current.depends_on + [dep for dep in cross if dep != task_id]))
            if merged != current.depends_on:
                store.update_task(task_id, depends_on=merged)

    for task_spec, _subgoal_id, depends_on in pending:
        dep_ids = [title_to_id[dep] for dep in depends_on]
        if dep_ids:
            store.update_task(title_to_id[task_spec.title], depends_on=dep_ids)
    return store.get_goal(goal.id)


def refresh_goal_state(store, goal_id: str) -> GoalStatus:
    """Roll task states up to the goal: all succeeded -> completed,
    any permanently failed or cancelled -> failed, otherwise active."""
    goal = store.get_goal(goal_id)
    if goal.status in (GoalStatus.COMPLETED.value, GoalStatus.FAILED.value, GoalStatus.CANCELLED.value):
        return GoalStatus(goal.status)
    tasks = store.list_tasks(goal_id=goal_id, limit=10_000)
    if tasks and all(task.status == TaskStatus.SUCCEEDED.value for task in tasks):
        store.update_goal(goal_id, status=GoalStatus.COMPLETED.value)
        return GoalStatus.COMPLETED
    if any(task.status in (TaskStatus.FAILED.value, TaskStatus.CANCELLED.value) for task in tasks):
        terminal_cancelled = all(
            task.status in (TaskStatus.SUCCEEDED.value, TaskStatus.FAILED.value, TaskStatus.CANCELLED.value)
            for task in tasks
        )
        if terminal_cancelled:
            store.update_goal(goal_id, status=GoalStatus.FAILED.value)
            return GoalStatus.FAILED
    return GoalStatus.ACTIVE


def refresh_subgoal_state(store, subgoal_id: str) -> Subgoal:
    """Roll the subgoal's tasks up: all succeeded -> completed, any failed ->
    failed, otherwise active."""
    subgoal = store.get_subgoal(subgoal_id)
    tasks = store.list_tasks(subgoal_id=subgoal_id, limit=10_000)
    if not tasks:
        return subgoal
    if all(task.status == TaskStatus.SUCCEEDED.value for task in tasks):
        return store.update_subgoal(subgoal_id, status="completed")
    if any(task.status == TaskStatus.FAILED.value for task in tasks):
        return store.update_subgoal(subgoal_id, status="failed")
    if any(task.status == TaskStatus.RUNNING.value for task in tasks):
        return store.update_subgoal(subgoal_id, status="active")
    return subgoal