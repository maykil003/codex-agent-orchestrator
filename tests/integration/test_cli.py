"""The CLI in-process: argument handling, JSON output, and command flow."""

from __future__ import annotations

import json

import pytest

from codex_orchestrator.cli import main

GOAL_FILE_BODY = """
title = "CLI goal"
[[tasks]]
title = "cli-task"
prompt = "p"
executor = "mock"
metadata = { mock = { output = "cli done" } }
"""


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("CODEX_ORCHESTRATOR_HOME", str(tmp_path / "state"))
    return tmp_path / "state"


@pytest.fixture
def goal_file(tmp_path):
    path = tmp_path / "goal.toml"
    path.write_text(GOAL_FILE_BODY, encoding="utf-8")
    return str(path)


def test_version(capsys) -> None:
    with pytest.raises(SystemExit) as exit_info:
        main(["--version"])
    assert exit_info.value.code == 0
    assert "codex-orchestrator" in capsys.readouterr().out


def test_init_creates_state(home, capsys) -> None:
    assert main(["init"]) == 0
    out = capsys.readouterr().out
    assert "wrote:" in out
    assert (home / "orchestrator.toml").is_file()
    assert (home / "orchestrator.db").is_file()
    # Second run refuses to clobber.
    assert main(["init"]) == 0
    assert "use --force" in capsys.readouterr().out


def test_goal_lifecycle_json(home, goal_file, capsys) -> None:
    assert main(["init"]) == 0
    capsys.readouterr()
    assert main(["--json", "goal", "add", goal_file]) == 0
    goal = json.loads(capsys.readouterr().out)
    assert goal["title"] == "CLI goal"

    assert main(["--json", "goal", "list"]) == 0
    goals = json.loads(capsys.readouterr().out)
    assert goals[0]["id"] == goal["goal_id"]

    assert main(["--json", "goal", "show", goal["goal_id"]]) == 0
    detail = json.loads(capsys.readouterr().out)
    assert detail["tasks"][0]["title"] == "cli-task"

    assert main(["goal", "delete", goal["goal_id"]]) == 0
    assert "deleted" in capsys.readouterr().out


def test_run_once_drains_the_queue(home, goal_file, capsys) -> None:
    assert main(["init"]) == 0
    assert main(["goal", "add", goal_file]) == 0
    capsys.readouterr()
    assert main(["run", "--once", "--no-dashboard", "--timeout", "30"]) == 0
    out = capsys.readouterr().out
    assert "drained:" in out
    assert "1 succeeded" in out

    assert main(["--json", "task", "list", "--status", "succeeded"]) == 0
    tasks = json.loads(capsys.readouterr().out)
    assert tasks[0]["status"] == "succeeded"


def test_status_and_events(home, goal_file, capsys) -> None:
    assert main(["init"]) == 0
    assert main(["goal", "add", goal_file]) == 0
    capsys.readouterr()
    assert main(["--json", "status"]) == 0
    snapshot = json.loads(capsys.readouterr().out)
    assert snapshot["stats"]["tasks"] == 1
    assert snapshot["health"][0]["name"] == "database"

    assert main(["events"]) == 0
    out = capsys.readouterr().out
    assert "goal.created" in out


def test_cron_commands(home, capsys) -> None:
    assert main(["init"]) == 0
    capsys.readouterr()
    assert main(["cron", "next", "0 9 * * 1", "--count", "3"]) == 0
    out = capsys.readouterr().out.strip().splitlines()
    assert len(out) == 3
    assert out[0].startswith("202")

    assert main(["cron", "add", "weekly", "0 9 * * 1", "standup"]) == 0
    assert "next run" in capsys.readouterr().out
    assert main(["cron", "list"]) == 0
    assert "weekly" in capsys.readouterr().out
    assert main(["cron", "remove", "weekly"]) == 0
    assert main(["cron", "list"]) == 0
    assert "no schedules" in capsys.readouterr().out


def test_control_commands(home, goal_file, capsys) -> None:
    assert main(["init"]) == 0
    assert main(["goal", "add", goal_file]) == 0
    capsys.readouterr()
    assert main(["--json", "goal", "list"]) == 0
    goal_id = json.loads(capsys.readouterr().out)[0]["id"]
    assert main(["--json", "pause", "goal", goal_id]) == 0
    assert json.loads(capsys.readouterr().out)["paused"] is True
    assert main(["--json", "resume", "goal", goal_id]) == 0
    assert json.loads(capsys.readouterr().out)["paused"] is False
    assert main(["cancel", "goal", goal_id]) == 0
    assert "cancelled" in capsys.readouterr().out


def test_plan_preview_without_codex(home, capsys) -> None:
    assert main(["plan", "--title", "Fix the flaky test"]) == 0
    out = capsys.readouterr().out
    assert "Research" in out and "Implement" in out and "Verify" in out


def test_task_add_and_show(home, goal_file, capsys) -> None:
    assert main(["init"]) == 0
    assert main(["goal", "add", goal_file]) == 0
    capsys.readouterr()
    assert main(["--json", "task", "add", "goal_x", "--title", "x", "--prompt", "p"]) != 0  # unknown goal
    assert main(["--json", "goal", "list"]) == 0
    goal_id = json.loads(capsys.readouterr().out)[0]["id"]
    assert main(["--json", "task", "add", goal_id, "--title", "extra", "--prompt", "p"]) == 0
    task = json.loads(capsys.readouterr().out)
    assert task["title"] == "extra"
    assert main(["--json", "task", "show", task["task_id"]]) == 0
    assert json.loads(capsys.readouterr().out)["task"]["title"] == "extra"


def test_errors_exit_with_code_2(home, capsys) -> None:
    assert main(["init"]) == 0
    assert main(["--json", "goal", "show", "goal_missing"]) == 2
    assert "error:" in capsys.readouterr().err


def test_doctor_reports_real_facts(home, capsys) -> None:
    assert main(["init"]) == 0
    capsys.readouterr()
    assert main(["--json", "doctor"]) == 0
    report = json.loads(capsys.readouterr().out)
    names = {check["check"] for check in report["checks"]}
    assert {"database", "home", "codex-binary", "codex-auth"} <= names
    assert report["executors"] == ["codex", "mock"]