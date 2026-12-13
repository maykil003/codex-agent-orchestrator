"""Configuration resolution, TOML parsing, and validation."""

from __future__ import annotations

import tomllib
from pathlib import Path

import pytest

from codex_orchestrator.config import (
    HOME_ENV_VAR,
    ConfigError,
    default_home,
    load_config,
)


def test_defaults_when_nothing_is_configured(config) -> None:
    assert config.core.workers == 2
    assert config.core.poll_interval_seconds == 1.0
    assert config.codex.sandbox == "workspace-write"
    assert config.codex.executor == "codex"
    assert config.codex.model == ""
    assert config.dashboard.port == 8787
    assert config.dashboard.host == "127.0.0.1"
    assert config.quota.max_concurrent_tasks == 4
    assert config.quota.retry_max_attempts == 5
    assert config.security.allowed_workspaces == ()
    assert config.security.redact is True
    assert config.core.db_path.name == "orchestrator.db"
    assert config.core.workspace_path.name == "workspaces"


def test_toml_file_is_merged_over_defaults(tmp_path) -> None:
    config_file = tmp_path / "orchestrator.toml"
    config_file.write_text(
        f"""
[orchestrator]
workers = 8
poll_interval_seconds = 0.5

[codex]
sandbox = "read-only"
model = "gpt-5-codex"

[dashboard]
port = 9001

[quota]
max_concurrent_tasks = 2
retry_jitter = 0.5

[security]
        allowed_workspaces = ["{(tmp_path / 'work').as_posix()}"]

[logging]
level = "DEBUG"
""",
        encoding="utf-8",
    )
    config = load_config(config_file, home=tmp_path / "state")
    assert config.core.workers == 8
    assert config.core.poll_interval_seconds == 0.5
    assert config.codex.sandbox == "read-only"
    assert config.codex.model == "gpt-5-codex"
    assert config.dashboard.port == 9001
    assert config.quota.max_concurrent_tasks == 2
    assert config.quota.retry_jitter == 0.5
    assert Path(config.security.allowed_workspaces[0]) == (tmp_path / "work").resolve()
    assert config.logging.level == "DEBUG"


def test_env_var_home_beats_default(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv(HOME_ENV_VAR, str(tmp_path / "from-env"))
    config = load_config()
    assert config.core.home == (tmp_path / "from-env").resolve()


def test_explicit_home_beats_env(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv(HOME_ENV_VAR, str(tmp_path / "from-env"))
    config = load_config(home=tmp_path / "from-flag")
    assert config.core.home == (tmp_path / "from-flag").resolve()


def test_missing_config_file_raises(tmp_path) -> None:
    with pytest.raises(ConfigError, match="config file not found"):
        load_config(tmp_path / "nope.toml")


@pytest.mark.parametrize(
    "body",
    [
        "[codex]\nsandbox = 'yolo'",
        "[orchestrator]\nworkers = 0",
        "[orchestrator]\nstale_run_seconds = 1",
        "[orchestrator]\npoll_interval_seconds = 0",
        "[dashboard]\nport = 70000",
        "[quota]\nretry_jitter = 2",
        "[logging]\nlevel = 'VERBOSE'",
        "[codex]\nbinary = ''",
    ],
)
def test_invalid_values_are_rejected(tmp_path, body: str) -> None:
    config_file = tmp_path / "orchestrator.toml"
    config_file.write_text(body, encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config(config_file, home=tmp_path / "state")


def test_unknown_section_key_is_rejected(tmp_path) -> None:
    config_file = tmp_path / "orchestrator.toml"
    config_file.write_text("[codex]\nbogus_key = 1\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="unknown keys"):
        load_config(config_file, home=tmp_path / "state")


def test_non_absolute_allowed_workspace_is_rejected(tmp_path) -> None:
    config_file = tmp_path / "orchestrator.toml"
    config_file.write_text("[security]\nallowed_workspaces = ['relative/path']\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="absolute"):
        load_config(config_file, home=tmp_path / "state")


def test_toml_is_valid_syntax_reference(tmp_path) -> None:
    """The documented default config must always parse."""
    from codex_orchestrator.defaults import DEFAULT_CONFIG_TOML

    parsed = tomllib.loads(DEFAULT_CONFIG_TOML)
    assert parsed["orchestrator"]["workers"] == 2
    assert parsed["codex"]["sandbox"] == "workspace-write"


def test_default_home_uses_cwd() -> None:
    assert default_home().name == ".codex-orchestrator"