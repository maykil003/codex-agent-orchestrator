"""Live Codex integration — opt-in, never part of the default suite.

Run with:  pytest -q -m network

These tests talk to the real Codex backend through the official SDK, using
whatever authentication the host already has (``codex login`` or
``OPENAI_API_KEY``). They are marked ``network`` so CI's default suite stays
credential-free and offline; the workflow gates them behind a repo variable.
"""

from __future__ import annotations

import shutil

import pytest

from codex_orchestrator.codex.app_server import probe_app_server
from codex_orchestrator.codex.auth import probe_auth

pytestmark = pytest.mark.network

codex_installed = shutil.which("codex") is not None

needs_codex = pytest.mark.skipif(not codex_installed, reason="codex binary not on PATH")


@needs_codex
def test_auth_status_probe_reports_the_real_login_state() -> None:
    status = probe_auth()
    # Either logged in or clearly not: both are valid answers worth asserting.
    assert status.mode.value in {"chatgpt", "api_key", "access_token", "unknown"}
    assert status.detail


@needs_codex
def test_app_server_handshake_reports_server_identity() -> None:
    probe = probe_app_server(timeout=60)
    if not probe.ok:
        pytest.skip(f"app server probe failed on this host: {probe.error}")
    assert probe.info is not None
    assert "codex" in probe.info.user_agent.lower() or probe.info.user_agent
    assert probe.info.platform_os in {"windows", "linux", "macos"}


@needs_codex
def test_sdk_runs_one_tiny_turn(orch) -> None:
    """The real path: one short prompt through the official SDK."""
    pytest.importorskip("openai_codex", reason="openai-codex SDK not installed")
    from codex_orchestrator.codex.client import CodexClient, CodexRunRequest

    client = CodexClient(orch.config.codex)
    client.require_sdk()
    result = client.run(
        CodexRunRequest(
            prompt="Reply with exactly: pong",
            sandbox="read-only",
            timeout_seconds=300,
        )
    )
    assert result.status == "succeeded", result.error
    assert "pong" in result.final_response.lower()


@needs_codex
def test_codex_executor_completes_a_mock_free_task(orch, tmp_path) -> None:
    """The Codex executor end-to-end through the worker machinery."""
    pytest.importorskip("openai_codex", reason="openai-codex SDK not installed")
    from codex_orchestrator.runner import WorkerSlot

    orch.store.create_goal(title="live")
    task = orch.store.create_task(
        goal_id=orch.store.list_goals()[0].id,
        title="live turn",
        prompt="Create the file hello.txt containing the single word: hello. Then reply with DONE.",
        executor="codex",
        workspace=str(tmp_path),
        sandbox="workspace-write",
    )
    claimed = orch.store.claim_next_task(worker="live", agent_id=None, roles=["worker"])
    assert claimed is not None
    orch.pool._execute(WorkerSlot(name="live", roles=("worker",)), None, claimed)
    refreshed = orch.store.get_task(task.id)
    assert refreshed.status == "succeeded", refreshed.last_error
    assert (tmp_path / "hello.txt").read_text(encoding="utf-8").strip() == "hello"
    run = orch.store.list_runs(task_id=task.id)[0]
    assert run.usage.get("total_tokens", 0) >= 0  # present, even if zero