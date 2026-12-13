"""Task lifecycle transition rules."""

from __future__ import annotations

from codex_orchestrator.models import task_transition_allowed


def test_happy_path_transitions() -> None:
    assert task_transition_allowed("pending", "ready")
    assert task_transition_allowed("ready", "running")
    assert task_transition_allowed("running", "succeeded")
    assert task_transition_allowed("running", "failed")
    assert task_transition_allowed("failed", "pending")  # retry requeues
    assert task_transition_allowed("running", "cancelled")


def test_terminal_states_are_terminal() -> None:
    assert not task_transition_allowed("succeeded", "running")
    assert not task_transition_allowed("succeeded", "pending")
    assert not task_transition_allowed("cancelled", "running")


def test_unknown_statuses_are_rejected() -> None:
    assert not task_transition_allowed("pending", "bogus")
    assert not task_transition_allowed("bogus", "pending")