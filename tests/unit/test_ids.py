"""Identifier shape checks."""

from __future__ import annotations

import pytest

from codex_orchestrator.ids import is_valid, new_id


def test_new_id_has_prefix_and_entropy() -> None:
    task_id = new_id("task")
    assert task_id.startswith("task_")
    assert is_valid("task", task_id)
    assert not is_valid("goal", task_id)
    assert not is_valid("task", "task_short")


def test_ids_are_unique() -> None:
    assert len({new_id("run") for _ in range(1000)}) == 1000


def test_unknown_prefix_is_rejected() -> None:
    with pytest.raises(ValueError):
        new_id("banana")