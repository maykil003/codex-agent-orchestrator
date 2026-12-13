"""Goal specs, creation from TOML, subgoal gating, and state rollup."""

from __future__ import annotations

import pytest

from codex_orchestrator.errors import ValidationError
from codex_orchestrator.goals import (
    create_goal_from_spec,
    load_goal_spec,
    parse_goal_spec,
    refresh_goal_state,
    refresh_subgoal_state,
)
from codex_orchestrator.models import GoalStatus

SPEC_TOML = """
title = "Demo"
description = "d"
priority = 3

[[subgoals]]
title = "One"
tasks = [{ title = "a", prompt = "pa" }, { title = "b", prompt = "pb", depends_on = ["a"] }]

[[subgoals]]
title = "Two"
depends_on = ["One"]
tasks = [{ title = "c", prompt = "pc" }]

[[tasks]]
title = "solo"
prompt = "ps"
"""


def test_parse_goal_spec() -> None:
    spec = parse_goal_spec({"title": "T", "tasks": [{"title": "a", "prompt": "p"}]})
    assert spec.title == "T"
    assert spec.tasks[0].title == "a"
    with pytest.raises(ValidationError, match="needs a title"):
        parse_goal_spec({"tasks": []})
    with pytest.raises(ValidationError, match="task needs a title"):
        parse_goal_spec({"title": "T", "tasks": [{"prompt": "p"}]})


def test_load_goal_spec_from_file(tmp_path) -> None:
    path = tmp_path / "goal.toml"
    path.write_text(SPEC_TOML, encoding="utf-8")
    spec = load_goal_spec(path)
    assert [s.title for s in spec.subgoals] == ["One", "Two"]
    assert spec.subgoals[0].tasks[1].depends_on == ("a",)


def test_create_goal_resolves_title_dependencies(store) -> None:
    spec = load_goal_spec_from_text()
    goal = create_goal_from_spec(store, spec)
    tasks = {task.title: task for task in store.list_tasks(goal_id=goal.id)}
    assert set(tasks) == {"a", "b", "c", "solo"}
    assert tasks["b"].depends_on == [tasks["a"].id]
    # Subgoal Two depends on subgoal One: every task in Two depends on One's tasks.
    assert set(tasks["c"].depends_on) == {tasks["a"].id, tasks["b"].id}
    assert tasks["solo"].depends_on == []


def test_subgoal_states_roll_up(store) -> None:
    goal = create_goal_from_spec(store, load_goal_spec_from_text())
    tasks = {task.title: task for task in store.list_tasks(goal_id=goal.id)}
    one = next(s for s in store.list_subgoals(goal.id) if s.title == "One")
    for title in ("a", "b"):
        store.update_task(tasks[title].id, status="running")
        store.update_task(tasks[title].id, status="succeeded")
    assert refresh_subgoal_state(store, one.id).status == "completed"
    # The goal is still active: c and solo have not run yet.
    assert refresh_goal_state(store, goal.id) is GoalStatus.ACTIVE
    for title in ("c", "solo"):
        store.update_task(tasks[title].id, status="running")
        store.update_task(tasks[title].id, status="succeeded")
    assert refresh_goal_state(store, goal.id) is GoalStatus.COMPLETED


def test_goal_fails_when_a_task_dies(store) -> None:
    goal = create_goal_from_spec(store, load_goal_spec_from_text())
    tasks = {task.title: task for task in store.list_tasks(goal_id=goal.id)}
    store.update_task(tasks["a"].id, status="running")
    store.update_task(tasks["a"].id, status="failed", last_error="x")
    store.update_task(tasks["c"].id, status="running")
    store.update_task(tasks["c"].id, status="succeeded")
    store.update_task(tasks["solo"].id, status="running")
    store.update_task(tasks["solo"].id, status="succeeded")
    store.update_task(tasks["b"].id, status="cancelled")
    assert refresh_goal_state(store, goal.id) is GoalStatus.FAILED


def test_self_dependency_in_spec_is_rejected(store) -> None:
    spec = parse_goal_spec({"title": "T", "tasks": [{"title": "a", "prompt": "p", "depends_on": ["a"]}]})
    with pytest.raises(ValidationError, match="itself"):
        create_goal_from_spec(store, spec)


def load_goal_spec_from_text():
    from codex_orchestrator.goals import GoalSpec, SubgoalSpec, TaskSpec

    return GoalSpec(
        title="Demo",
        subgoals=(
            SubgoalSpec(
                title="One",
                tasks=(
                    TaskSpec(title="a", prompt="pa"),
                    TaskSpec(title="b", prompt="pb", depends_on=("a",)),
                ),
            ),
            SubgoalSpec(
                title="Two",
                depends_on=("One",),
                tasks=(TaskSpec(title="c", prompt="pc"),),
            ),
        ),
        tasks=(TaskSpec(title="solo", prompt="ps"),),
    )