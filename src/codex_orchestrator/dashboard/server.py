"""The live dashboard: read-mostly HTTP API plus a server-sent-events stream.

Implemented on the standard library (``http.server``) so the dashboard has no
framework dependency and runs anywhere the CLI does. Endpoints:

* ``GET /`` and ``/static/*``      — the single-page UI
* ``GET /api/status``              — snapshot: counts, running, ready, quota
* ``GET /api/goals``               — goals with rolled-up task state
* ``GET /api/goals/<id>``          — goal, subgoals, tasks
* ``GET /api/tasks``               — task list, filterable
* ``GET /api/tasks/<id>``          — task, its runs, checkpoints
* ``GET /api/events?since_id=``    — durable event feed
* ``GET /api/health``              — diagnostic checks
* ``GET /api/stream``               — SSE: status + events every second
* ``POST /api/commands``           — pause/resume/cancel/retry

The default bind address is loopback. Binding to ``0.0.0.0`` exposes control
endpoints to the network: do it only behind authentication you own.
"""

from __future__ import annotations

import json
import logging
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from ..errors import OrchestratorError
from ..events import Event
from ..security import redact

logger = logging.getLogger("codex_orchestrator.dashboard")

STATIC_DIR = Path(__file__).parent / "static"

_COMMANDS = {
    "pause": lambda orch, kind, target: orch.pause(kind, target),
    "resume": lambda orch, kind, target: orch.resume(kind, target),
    "cancel": lambda orch, kind, target: orch.cancel(kind, target),
    "retry": lambda orch, kind, target: orch.retry(target),
}


class DashboardHandler(BaseHTTPRequestHandler):
    """Routes every request against the orchestrator instance."""

    server_version = "CodexOrchestrator/0.1"
    protocol_version = "HTTP/1.1"

    @property
    def orch(self):
        return self.server.orchestrator  # type: ignore[attr-defined]

    # ---------------------------------------------------------------------- plumbing

    def log_message(self, format: str, *args: Any) -> None:
        logger.debug("dashboard %s - %s", self.address_string(), format % args)

    def _send_json(self, payload: Any, status: int = 200) -> None:
        body = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_text(self, text: str, content_type: str, status: int = 200) -> None:
        body = text.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_body(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length") or 0)
        if not length:
            return {}
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as exc:
            raise OrchestratorError("request body must be JSON") from exc
        if not isinstance(data, dict):
            raise OrchestratorError("request body must be a JSON object")
        return data

    # ------------------------------------------------------------------ GET routes

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        route = parsed.path.rstrip("/") or "/"
        query = parse_qs(parsed.query)
        try:
            if route == "/":
                self._send_text((STATIC_DIR / "index.html").read_text(encoding="utf-8"), "text/html; charset=utf-8")
                return
            if route == "/static/app.js":
                self._send_text((STATIC_DIR / "app.js").read_text(encoding="utf-8"), "text/javascript")
                return
            if route == "/static/styles.css":
                self._send_text((STATIC_DIR / "styles.css").read_text(encoding="utf-8"), "text/css")
                return
            if route == "/api/status":
                self._send_json(self.orch.status())
                return
            if route == "/api/goals":
                self._send_json({"goals": self._goals_payload()})
                return
            if route.startswith("/api/goals/"):
                self._send_json(self._goal_detail(route.rsplit("/", 1)[-1]))
                return
            if route == "/api/tasks":
                self._send_json({"tasks": self._tasks_payload(query)})
                return
            if route.startswith("/api/tasks/"):
                self._send_json(self._task_detail(route.rsplit("/", 1)[-1]))
                return
            if route == "/api/events":
                since = int(query.get("since_id", ["0"])[0])
                self._send_json({"events": [self._event_view(e) for e in self.orch.store.list_events(since_id=since, limit=200)]})
                return
            if route == "/api/health":
                self._send_json(
                    {"checks": [_check_view(c) for c in self.orch.health()], "healthy": self.orch.healthy}
                )
                return
            if route == "/api/stream":
                self._stream(query)
                return
            self._send_json({"error": f"not found: {route}"}, status=HTTPStatus.NOT_FOUND)
        except OrchestratorError as exc:
            self._send_json({"error": str(exc)}, status=HTTPStatus.BAD_REQUEST)
        except Exception as exc:
            logger.exception("dashboard GET %s failed", route)
            self._send_json({"error": str(exc)}, status=HTTPStatus.INTERNAL_SERVER_ERROR)

    # ----------------------------------------------------------------- POST routes

    def do_POST(self) -> None:
        route = urlparse(self.path).path.rstrip("/")
        try:
            body = self._read_body()
            if route != "/api/commands":
                self._send_json({"error": f"not found: {route}"}, status=HTTPStatus.NOT_FOUND)
                return
            command = str(body.get("command", ""))
            kind = str(body.get("kind", "task"))
            target = str(body.get("id", ""))
            if command not in _COMMANDS or not target:
                self._send_json(
                    {"error": "body needs {command: pause|resume|cancel|retry, kind, id}"},
                    status=HTTPStatus.BAD_REQUEST,
                )
                return
            result = _COMMANDS[command](self.orch, kind, target)
            self._send_json({"ok": True, "command": command, "result": result})
        except OrchestratorError as exc:
            self._send_json({"error": str(exc)}, status=HTTPStatus.BAD_REQUEST)
        except Exception as exc:
            logger.exception("dashboard POST %s failed", route)
            self._send_json({"error": str(exc)}, status=HTTPStatus.INTERNAL_SERVER_ERROR)

    # ------------------------------------------------------------------ SSE stream

    def _stream(self, query: dict[str, list[str]]) -> None:
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        last_event_id = 0
        try:
            while not self.orch._closing:
                snapshot = self.orch.status(limit=10)
                events = self.orch.store.list_events(since_id=last_event_id, limit=100)
                for event in events:
                    last_event_id = max(last_event_id, event.id)
                payload = json.dumps(
                    {"status": snapshot, "events": [self._event_view(e) for e in events]}, default=str
                )
                self.wfile.write(f"data: {payload}\n\n".encode())
                self.wfile.flush()
                threading.Event().wait(1.0)
        except (BrokenPipeError, ConnectionResetError, OSError):
            return

    # -------------------------------------------------------------------- payloads

    def _goals_payload(self) -> list[dict[str, Any]]:
        payload = []
        for goal in self.orch.store.list_goals():
            tasks = self.orch.store.list_tasks(goal_id=goal.id, limit=1000)
            payload.append(
                {
                    "id": goal.id,
                    "title": goal.title,
                    "status": goal.status,
                    "paused": goal.paused,
                    "priority": goal.priority,
                    "counts": _status_counts(tasks),
                    "created_at": goal.created_at,
                }
            )
        return payload

    def _goal_detail(self, goal_id: str) -> dict[str, Any]:
        goal = self.orch.store.get_goal(goal_id)
        subgoals = []
        for subgoal in self.orch.store.list_subgoals(goal_id):
            tasks = self.orch.store.list_tasks(subgoal_id=subgoal.id, limit=1000)
            subgoals.append(
                {
                    "id": subgoal.id,
                    "title": subgoal.title,
                    "status": subgoal.status,
                    "depends_on": subgoal.depends_on,
                    "counts": _status_counts(tasks),
                    "tasks": [self._task_view(t) for t in tasks],
                }
            )
        tasks = self.orch.store.list_tasks(goal_id=goal_id, limit=1000)
        return {
            "goal": {"id": goal.id, "title": goal.title, "description": goal.description, "status": goal.status, "paused": goal.paused},
            "subgoals": subgoals,
            "tasks": [self._task_view(t) for t in tasks],
            "counts": _status_counts(tasks),
        }

    def _tasks_payload(self, query: dict[str, list[str]]) -> list[dict[str, Any]]:
        status = query.get("status", [None])[0]
        limit = int(query.get("limit", ["200"])[0])
        return [self._task_view(t) for t in self.orch.store.list_tasks(status=status, limit=limit)]

    def _task_detail(self, task_id: str) -> dict[str, Any]:
        task = self.orch.store.get_task(task_id)
        runs = self.orch.store.list_runs(task_id=task_id, limit=50)
        checkpoints = self.orch.store.list_checkpoints(task_id, limit=20)
        return {
            "task": self._task_view(task, full=True),
            "runs": [
                {
                    "id": run.id,
                    "attempt": run.attempt,
                    "status": run.status,
                    "worker": run.worker,
                    "started_at": run.started_at,
                    "finished_at": run.finished_at,
                    "usage": run.usage,
                    "error": redact(run.error or ""),
                    "log_excerpt": redact(run.log_excerpt or ""),
                    "codex_thread_id": run.codex_thread_id,
                }
                for run in runs
            ],
            "checkpoints": [
                {"id": cp.id, "kind": cp.kind, "created_at": cp.created_at, "data": cp.data} for cp in checkpoints
            ],
        }

    @staticmethod
    def _task_view(task, full: bool = False) -> dict[str, Any]:
        view = {
            "id": task.id,
            "title": task.title,
            "status": task.status,
            "goal_id": task.goal_id,
            "subgoal_id": task.subgoal_id,
            "priority": task.priority,
            "attempts": task.attempts,
            "max_attempts": task.max_attempts,
            "paused": task.paused,
            "executor": task.executor,
            "agent_role": task.agent_role,
            "depends_on": task.depends_on,
            "last_error": redact(task.last_error or ""),
        }
        if full:
            view["prompt"] = task.prompt
            view["result"] = task.result
            view["metadata"] = task.metadata
            view["scheduled_for"] = task.scheduled_for
        return view

    @staticmethod
    def _event_view(event: Event) -> dict[str, Any]:
        return {
            "id": event.id,
            "ts": event.ts,
            "type": event.type,
            "entity": event.entity,
            "entity_id": event.entity_id,
            "level": event.level,
            "payload": _redacted(event.payload),
        }


def _redacted(payload: dict[str, Any]) -> dict[str, Any]:
    from ..security import redact_mapping

    return redact_mapping(payload)


def _check_view(check) -> dict[str, Any]:
    return {"name": check.name, "status": check.status.value, "detail": check.detail}


def _status_counts(tasks) -> dict[str, int]:
    counts: dict[str, int] = {}
    for task in tasks:
        counts[task.status] = counts.get(task.status, 0) + 1
    return counts


class DashboardServer:
    """Threaded HTTP server bound to the configured host/port."""

    def __init__(self, orchestrator, host: str, port: int) -> None:
        self._orchestrator = orchestrator
        self._server = ThreadingHTTPServer((host, port), DashboardHandler)
        self._server.orchestrator = orchestrator  # type: ignore[attr-defined]
        self._server.daemon_threads = True
        self._thread: threading.Thread | None = None
        self.host, self.port = self._server.server_address[0], self._server.server_address[1]

    def start(self) -> None:
        self._thread = threading.Thread(target=self._server.serve_forever, name="dashboard", daemon=True)
        self._thread.start()

    def shutdown(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        if self._thread is not None:
            self._thread.join(timeout=5.0)
            self._thread = None

    @property
    def url(self) -> str:
        host = self.host if isinstance(self.host, str) else str(self.host)
        return f"http://{host}:{self.port}/"


def serve(orchestrator, *, host: str | None = None, port: int | None = None) -> DashboardServer:
    """Create and start the dashboard; returns the running server."""
    server = DashboardServer(
        orchestrator, host or orchestrator.config.dashboard.host, port or orchestrator.config.dashboard.port
    )
    server.start()
    logger.info("dashboard listening on %s", server.url)
    return server


def serve_in_thread(orchestrator) -> DashboardServer:
    return serve(orchestrator)