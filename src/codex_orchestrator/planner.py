"""Planners: turn a goal description into a GoalSpec.

Two sources, both explicit about what they are:

* :func:`skeleton_plan` — a deterministic three-phase skeleton (research,
  implement, verify) with sequential dependencies. Works offline, needs no
  model call, and is what ``codex-orchestrator plan`` uses by default.
* :func:`codex_plan` — asks Codex to expand the goal into a task list, then
  parses its answer defensively. Requires authentication and is opt-in via
  ``plan --with-codex``. If the model's answer cannot be parsed, the caller
  gets the raw text back rather than a broken plan.

Nothing here calls the model implicitly.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from .errors import ValidationError
from .goals import GoalSpec, SubgoalSpec, TaskSpec


def skeleton_plan(title: str, description: str = "", *, priority: int = 0) -> GoalSpec:
    """The default offline plan: research -> implement -> verify."""
    base_prompt = description or title
    return GoalSpec(
        title=title,
        description=description,
        priority=priority,
        subgoals=(
            SubgoalSpec(
                title="Research",
                description=f"Understand the current state for: {title}",
                tasks=(
                    TaskSpec(
                        title="Investigate current state",
                        prompt=f"Investigate the repository and report the current state relevant to: {base_prompt}",
                        agent_role="researcher",
                    ),
                ),
            ),
            SubgoalSpec(
                title="Implement",
                description=f"Do the work for: {title}",
                depends_on=("Research",),
                tasks=(
                    TaskSpec(
                        title="Implement changes",
                        prompt=f"Implement the changes required by: {base_prompt}",
                        agent_role="worker",
                    ),
                ),
            ),
            SubgoalSpec(
                title="Verify",
                description=f"Verify the result of: {title}",
                depends_on=("Implement",),
                tasks=(
                    TaskSpec(
                        title="Verify result",
                        prompt=f"Verify the work for {title}: run tests or checks and report findings.",
                        agent_role="reviewer",
                    ),
                ),
            ),
        ),
    )


@dataclass(frozen=True)
class PlanDraft:
    """A plan that came back from Codex, before validation."""

    spec: GoalSpec | None
    raw_text: str
    error: str | None = None


def _coerce_task(raw: Any, index: int) -> TaskSpec:
    if not isinstance(raw, Mapping):
        raise ValidationError(f"task {index} is not an object")
    title = str(raw.get("title", f"task-{index + 1}"))
    return TaskSpec(
        title=title,
        prompt=str(raw.get("prompt", raw.get("description", title))),
        depends_on=tuple(str(dep) for dep in raw.get("depends_on", []) or []),
        agent_role=str(raw.get("agent_role", "worker")),
        priority=int(raw.get("priority", 0) or 0),
    )


def parse_codex_plan(title: str, text: str) -> PlanDraft:
    """Parse a Codex answer into a GoalSpec.

    Accepts a JSON object (fenced or bare) with ``subgoals`` and/or ``tasks``.
    Anything unparseable is returned as raw text with the error, never guessed.
    """
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.strip("`")
        if cleaned[:4].lower() == "json":
            cleaned = cleaned[4:]
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start == -1 or end == -1 or end <= start:
        return PlanDraft(spec=None, raw_text=text, error="no JSON object found in the plan response")
    try:
        data = json.loads(cleaned[start : end + 1])
    except json.JSONDecodeError as exc:
        return PlanDraft(spec=None, raw_text=text, error=f"invalid JSON in plan response: {exc}")
    if not isinstance(data, dict):
        return PlanDraft(spec=None, raw_text=text, error="plan response is not a JSON object")
    subgoals = []
    for position, raw_sub in enumerate(data.get("subgoals", []) or []):
        if not isinstance(raw_sub, Mapping):
            return PlanDraft(spec=None, raw_text=text, error=f"subgoal {position} is not an object")
        subgoals.append(
            SubgoalSpec(
                title=str(raw_sub.get("title", f"subgoal-{position + 1}")),
                description=str(raw_sub.get("description", "")),
                depends_on=tuple(str(dep) for dep in raw_sub.get("depends_on", []) or []),
                tasks=tuple(_coerce_task(task, i) for i, task in enumerate(raw_sub.get("tasks", []) or [])),
            )
        )
    tasks = tuple(_coerce_task(task, i) for i, task in enumerate(data.get("tasks", []) or []))
    if not subgoals and not tasks:
        return PlanDraft(spec=None, raw_text=text, error="plan response contains no subgoals or tasks")
    spec = GoalSpec(
        title=str(data.get("title", title)),
        description=str(data.get("description", "")),
        priority=int(data.get("priority", 0) or 0),
        subgoals=tuple(subgoals),
        tasks=tasks,
    )
    return PlanDraft(spec=spec, raw_text=text, error=None)


def codex_plan_prompt(title: str, description: str) -> str:
    """The instruction we send to Codex when planning interactively."""
    return (
        "Expand this goal into a concrete task plan. Reply with ONLY a JSON object: "
        '{"title": "...", "description": "...", "subgoals": [{"title": "...", "description": "...", '
        '"depends_on": ["<other subgoal title>"], "tasks": [{"title": "...", "prompt": "<executable '
        'instruction>", "depends_on": ["<task title in the same goal>"], "agent_role": "worker|researcher|'
        'reviewer"}]}]}. Every task prompt must be self-contained. Goal: ' + title
        + (f" -- {description}" if description else "")
    )