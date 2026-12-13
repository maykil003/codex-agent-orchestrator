"""Shared fixtures: an isolated state directory, config, and connected store."""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path

import pytest

from codex_orchestrator.config import load_config
from codex_orchestrator.db import Store


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Tests never read the developer's real home or config."""
    monkeypatch.delenv("CODEX_ORCHESTRATOR_HOME", raising=False)
    monkeypatch.delenv("CODEX_ORCHESTRATOR_CONFIG", raising=False)


@pytest.fixture
def home(tmp_path: Path) -> Path:
    return tmp_path / "state"


@pytest.fixture
def config(home: Path):
    return load_config(overrides={"home": str(home)})


@pytest.fixture
def store(config) -> Store:
    with Store(config.core.db_path) as store:
        yield store

def wait_until(predicate: Callable[[], bool], timeout: float = 15.0, interval: float = 0.02) -> bool:
    """Poll a predicate until it holds; returns False on timeout (never a race)."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()
