"""Secret redaction and the workspace guard."""

from __future__ import annotations

import sys

import pytest

from codex_orchestrator.errors import SecurityError
from codex_orchestrator.security import WorkspaceGuard, redact, redact_mapping


@pytest.mark.parametrize(
    "text",
    [
        "api_key=sk-1234567890abcdef",
        "Authorization: Bearer abcdef1234567890",
        "token: ghp_16charsecret123456",
        "AWS key AKIAIOSFODNN7EXAMPLE",
        'password = "hunter2hunter2"',
        "xoxb-1234567890-abcdefghij",
    ],
)
def test_secret_patterns_are_redacted(text: str) -> None:
    cleaned = redact(text)
    assert "REDACTED" in cleaned
    for fragment in ("sk-1234567890", "abcdef1234567890", "ghp_16charsecret123456", "AKIAIOSFODNN7EXAMPLE",
                     "hunter2hunter2", "xoxb-1234567890"):
        assert fragment not in cleaned


def test_redaction_is_idempotent_and_keeps_context() -> None:
    once = redact("prefix api_key=sk-abcdef123456 suffix")
    assert "prefix" in once and "suffix" in once
    assert redact(once) == once


def test_redact_mapping_walks_nested_structures() -> None:
    payload = {"error": "failed with token=sk-abcdefgh12345678", "nested": {"list": ["ghp_abcdefghijklmnop"]}}
    cleaned = redact_mapping(payload)
    assert "REDACTED" in cleaned["error"]
    assert "REDACTED" in cleaned["nested"]["list"][0]
    assert payload["nested"]["list"][0].startswith("ghp_")  # input untouched


def test_default_workspace_lives_in_home(tmp_path) -> None:
    guard = WorkspaceGuard((), tmp_path / "home")
    decision = guard.resolve(None, "task_x")
    assert decision.path == (tmp_path / "home" / "workspaces" / "task_x").resolve()
    assert decision.created is True
    assert decision.path.is_dir()


def test_explicit_workspace_inside_allowed_root(tmp_path) -> None:
    root = tmp_path / "allowed"
    root.mkdir()
    guard = WorkspaceGuard((str(root),), tmp_path / "home")
    decision = guard.resolve(str(root / "job"), "task_x")
    assert decision.path == (root / "job").resolve()
    assert decision.path.is_dir()


def test_explicit_workspace_outside_allowed_root_is_rejected(tmp_path) -> None:
    guard = WorkspaceGuard((str(tmp_path / "allowed"),), tmp_path / "home")
    with pytest.raises(SecurityError, match="outside the allowed roots"):
        guard.resolve(str(tmp_path / "elsewhere"), "task_x")


def test_relative_workspace_resolves_under_first_root(tmp_path) -> None:
    root = tmp_path / "allowed"
    root.mkdir()
    guard = WorkspaceGuard((str(root),), tmp_path / "home")
    decision = guard.resolve("job", "task_x")
    assert decision.path == (root / "job").resolve()


def test_parent_traversal_is_rejected(tmp_path) -> None:
    guard = WorkspaceGuard((), tmp_path / "home")
    with pytest.raises(SecurityError, match=r"'\.\.'"):
        guard.resolve("../escape", "task_x")


@pytest.mark.skipif(sys.platform != "win32" and not hasattr(__import__("os"), "symlink"), reason="needs symlinks")
def test_symlink_escape_is_rejected(tmp_path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    root = tmp_path / "home" / "workspaces"
    root.mkdir(parents=True)
    link = root / "sneaky"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("symlink creation not permitted on this host")
    guard = WorkspaceGuard((), tmp_path / "home")
    with pytest.raises(SecurityError, match=r"escapes"):
        guard.resolve(str(link), "task_x")