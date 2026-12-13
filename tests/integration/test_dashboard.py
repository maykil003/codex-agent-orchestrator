"""The dashboard over real HTTP: REST endpoints, SSE stream, and control."""

from __future__ import annotations

import json
import socket
import urllib.error
import urllib.request

from codex_orchestrator.dashboard import DashboardServer


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _get(port: int, path: str, timeout: float = 10.0):
    with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=timeout) as response:
        return response.status, response.read().decode("utf-8")


def _post(port: int, path: str, payload: dict):
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=10) as response:
        return response.status, json.loads(response.read().decode("utf-8"))


def test_dashboard_serves_ui_api_and_control(orch) -> None:
    goal = orch.add_goal(title="Dashboard goal", prompt="do the thing")
    port = _free_port()
    server = DashboardServer(orch, "127.0.0.1", port)
    server.start()
    try:
        status, body = _get(port, "/")
        assert status == 200
        assert "Codex Agent Orchestrator" in body

        status, body = _get(port, "/static/app.js")
        assert status == 200
        assert "EventSource" in body

        status, body = _get(port, "/api/status")
        assert status == 200
        snapshot = json.loads(body)
        assert snapshot["stats"]["goals"] == 1
        assert snapshot["stats"]["tasks"] == 1

        status, body = _get(port, "/api/goals")
        goals = json.loads(body)["goals"]
        assert goals[0]["id"] == goal.id

        status, body = _get(port, f"/api/goals/{goal.id}")
        assert json.loads(body)["goal"]["title"] == "Dashboard goal"

        status, body = _get(port, "/api/tasks")
        assert len(json.loads(body)["tasks"]) == 1

        task = orch.store.list_tasks(goal_id=goal.id)[0]
        status, body = _get(port, f"/api/tasks/{task.id}")
        assert json.loads(body)["task"]["id"] == task.id

        status, body = _get(port, "/api/events?since_id=0")
        assert isinstance(json.loads(body)["events"], list)

        status, body = _get(port, "/api/health")
        health = json.loads(body)
        assert health["healthy"] is True
        assert {check["name"] for check in health["checks"]} >= {"database", "codex-binary"}

        status, payload = _post(port, "/api/commands", {"command": "pause", "kind": "goal", "id": goal.id})
        assert status == 200
        assert payload["ok"] is True
        assert orch.store.get_goal(goal.id).paused is True

        status, payload = _post(port, "/api/commands", {"command": "resume", "kind": "goal", "id": goal.id})
        assert payload["result"]["paused"] is False

        status, payload = _post(port, "/api/commands", {"command": "retry", "kind": "task", "id": task.id})
        assert payload["ok"] is True
    finally:
        server.shutdown()


def test_dashboard_rejects_bad_commands(orch) -> None:
    port = _free_port()
    server = DashboardServer(orch, "127.0.0.1", port)
    server.start()
    try:
        try:
            _post(port, "/api/commands", {"command": "explode", "kind": "goal", "id": "goal_x"})
            raise AssertionError("expected HTTP 400")
        except urllib.error.HTTPError as exc:
            assert exc.code == 400
        try:
            _get(port, "/api/nope")
            raise AssertionError("expected HTTP 404")
        except urllib.error.HTTPError as exc:
            assert exc.code == 404
    finally:
        server.shutdown()


def test_stream_emits_status_and_events(orch) -> None:
    orch.add_goal(title="Stream goal", prompt="p")
    port = _free_port()
    server = DashboardServer(orch, "127.0.0.1", port)
    server.start()
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/stream", timeout=10) as response:
            assert response.status == 200
            assert response.headers["Content-Type"].startswith("text/event-stream")
            line = response.readline().decode("utf-8")
            assert line.startswith("data: ")
            payload = json.loads(line[len("data: "):].strip())
            assert payload["status"]["stats"]["goals"] == 1
            assert isinstance(payload["events"], list)
    finally:
        server.shutdown()