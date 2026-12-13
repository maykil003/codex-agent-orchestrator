"""Integration fixtures: construct a mock-executor orchestrator per test.

Tasks created by these tests use the offline ``mock`` executor, so the whole
lifecycle — claiming, heartbeats, retries, checkpoints, recovery, cascades —
runs with no network and no credentials. Codex-backed paths have their own
``network``-marked module.
"""
from __future__ import annotations

import time

import pytest

from codex_orchestrator.config import load_config
from codex_orchestrator.orchestrator import Orchestrator


@pytest.fixture
def config(tmp_path):
    return load_config(
        overrides={
            "home": str(tmp_path / "state"),
            "workers": 2,
            "poll_interval_seconds": 0.02,
            "heartbeat_interval_seconds": 0.2,
            "stale_run_seconds": 2.0,
        }
    )


@pytest.fixture
def orch(tmp_path, config):
    orchestrator = Orchestrator(config)
    yield orchestrator
    orchestrator.close()


@pytest.fixture
def spec_factory(tmp_path):
    """Write a TOML goal file and return its path."""

    def _write(body: str) -> str:
        path = tmp_path / "goal.toml"
        path.write_text(body, encoding="utf-8")
        return str(path)

    return _write


def wait_until(predicate, timeout: float = 15.0, interval: float = 0.02) -> bool:
    """Poll a predicate until it holds; returns False on timeout (never a race)."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()
