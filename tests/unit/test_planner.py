"""Planner: deterministic skeleton and defensive Codex-plan parsing."""

from __future__ import annotations

import pytest

from codex_orchestrator.planner import (
    codex_plan_prompt,
    parse_codex_plan,
    skeleton_plan,
)


def test_skeleton_plan_shape() -> None:
    spec = skeleton_plan("Ship X", "make it work")
    titles = [subgoal.title for subgoal in spec.subgoals]
    assert titles == ["Research", "Implement", "Verify"]
    assert spec.subgoals[1].depends_on == ("Research",)
    assert len(spec.subgoals[0].tasks) == 1
    assert spec.subgoals[0].tasks[0].agent_role == "researcher"


def test_parse_codex_plan_from_fenced_json() -> None:
    payload = """Here is the plan:
```json
{"title": "T", "subgoals": [
  {"title": "Research", "tasks": [{"title": "look", "prompt": "do it"}]},
  {"title": "Build", "depends_on": ["Research"], "tasks": [
     {"title": "make", "prompt": "make it", "depends_on": ["look"], "agent_role": "worker"}]}
]}
```
"""
    draft = parse_codex_plan("T", payload)
    assert draft.error is None
    assert draft.spec is not None
    assert [s.title for s in draft.spec.subgoals] == ["Research", "Build"]
    assert draft.spec.subgoals[1].tasks[0].depends_on == ("look",)


def test_parse_codex_plan_goal_level_tasks() -> None:
    draft = parse_codex_plan("T", '{"tasks": [{"title": "only"}]}')
    assert draft.spec is not None
    assert draft.spec.tasks[0].title == "only"


@pytest.mark.parametrize(
    "text",
    ["no json here", "{broken", '{"subgoals": []}', "[1, 2, 3]"],
)
def test_parse_codex_plan_reports_unparseable_answers(text: str) -> None:
    draft = parse_codex_plan("T", text)
    assert draft.spec is None
    assert draft.error
    assert draft.raw_text == text


def test_plan_prompt_mentions_json_contract() -> None:
    prompt = codex_plan_prompt("T", "desc")
    assert "JSON" in prompt
    assert "subgoals" in prompt