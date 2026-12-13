"""The SQLite store: every read and write the orchestrator performs.

Design notes
------------
* One lock guards the connection (``check_same_thread=False``); writes are
  short, so workers and the dashboard can share a store safely. Separate
  *processes* (multi-process workers) are handled by WAL + ``busy_timeout``.
* Claiming a task and inserting its run row happen in a single transaction, so
  a crash between the two is impossible.
* JSON columns are validated at the model boundary via the dataclasses in
  :mod:`codex_orchestrator.models`.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..errors import ConflictError, NotFoundError, StorageError, ValidationError
from ..ids import new_id
from ..models import (
    AgentRecord,
    Checkpoint,
    EventRecord,
    Goal,
    GoalStatus,
    RunStatus,
    Schedule,
    Subgoal,
    SubgoalStatus,
    Task,
    TaskRun,
    TaskStatus,
    task_transition_allowed,
)
from ..timeutil import to_iso, utcnow
from .schema import LATEST_VERSION, MIGRATIONS

_TASK_FIELDS = (
    "title",
    "prompt",
    "status",
    "priority",
    "attempts",
    "max_attempts",
    "paused",
    "executor",
    "agent_role",
    "workspace",
    "model",
    "sandbox",
    "scheduled_for",
    "depends_on",
    "last_error",
    "result",
    "metadata",
    "subgoal_id",
)

_JSON_TASK_FIELDS = {"depends_on", "result", "metadata"}
_JSON_GOAL_FIELDS = {"metadata"}


@dataclass(frozen=True)
class Claimed:
    """A task and its freshly created run, claimed atomically together."""

    task: Task
    run: TaskRun


class Store:
    """Persistent state for goals, subgoals, tasks, runs, agents, and events."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self._lock = threading.RLock()
        self._conn: sqlite3.Connection | None = None

    # ------------------------------------------------------------------ setup

    def connect(self) -> Store:
        """Open (creating parents), configure pragmas, and migrate."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.path), check_same_thread=False, timeout=30.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=30000")
        conn.execute("PRAGMA synchronous=NORMAL")
        self._conn = conn
        self.migrate()
        return self

    def migrate(self) -> None:
        """Apply any unapplied migration. Each version's SQL is idempotent."""
        conn = self._require_conn()
        # Bootstrap first: the version table cannot be read before it exists.
        conn.executescript(
            "CREATE TABLE IF NOT EXISTS schema_migrations ("
            "version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL);"
        )
        applied = {row["version"] for row in conn.execute("SELECT version FROM schema_migrations")}
        for version, sql in MIGRATIONS:
            if version in applied:
                continue
            # executescript commits any open transaction before running, so the
            # schema lands as its own unit and the version row is recorded next.
            conn.executescript(sql)
            conn.execute(
                "INSERT OR REPLACE INTO schema_migrations (version, applied_at) VALUES (?, ?)",
                (version, to_iso(utcnow())),
            )
            applied.add(version)
        self._conn_version = LATEST_VERSION

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None

    def __enter__(self) -> Store:
        self.connect()
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        conn = self._require_conn()
        with self._lock:
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
            except BaseException:
                conn.execute("ROLLBACK")
                raise
            conn.execute("COMMIT")

    def _require_conn(self) -> sqlite3.Connection:
        with self._lock:
            if self._conn is None:
                raise StorageError("store is not connected; call connect() first")
            return self._conn

    def _rows(self, sql: str, params: Sequence[Any] = ()) -> list[sqlite3.Row]:
        conn = self._require_conn()
        with self._lock:
            return list(conn.execute(sql, tuple(params)))

    def _row(self, sql: str, params: Sequence[Any] = ()) -> sqlite3.Row | None:
        rows = self._rows(sql, params)
        return rows[0] if rows else None

    # ------------------------------------------------------------------ goals

    def create_goal(
        self,
        *,
        title: str,
        description: str = "",
        priority: int = 0,
        paused: bool = False,
        workspace: str | None = None,
        deadline: str | None = None,
        metadata: Mapping[str, Any] | None = None,
        goal_id: str | None = None,
    ) -> Goal:
        if not title or not title.strip():
            raise ValidationError("goal title must not be empty")
        goal_id = goal_id or new_id("goal")
        now = to_iso(utcnow())
        with self._transaction() as conn:
            conn.execute(
                """INSERT INTO goals (id, title, description, status, priority, paused, workspace,
                                        deadline, metadata, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    goal_id,
                    title.strip(),
                    description,
                    GoalStatus.ACTIVE.value,
                    priority,
                    int(paused),
                    workspace,
                    deadline,
                    json.dumps(dict(metadata or {})),
                    now,
                    now,
                ),
            )
        return self.get_goal(goal_id)

    def get_goal(self, goal_id: str) -> Goal:
        row = self._row("SELECT * FROM goals WHERE id = ?", (goal_id,))
        if row is None:
            raise NotFoundError(f"goal {goal_id!r} not found")
        return Goal.from_row(row)

    def list_goals(self, *, status: str | None = None, limit: int = 200) -> list[Goal]:
        sql = "SELECT * FROM goals"
        params: list[Any] = []
        if status is not None:
            sql += " WHERE status = ?"
            params.append(status)
        sql += " ORDER BY priority DESC, created_at ASC LIMIT ?"
        params.append(limit)
        return [Goal.from_row(row) for row in self._rows(sql, params)]

    def update_goal(self, goal_id: str, **fields: Any) -> Goal:
        allowed = {
            "title",
            "description",
            "status",
            "priority",
            "paused",
            "workspace",
            "deadline",
            "metadata",
        }
        unknown = sorted(set(fields) - allowed)
        if unknown:
            raise ValidationError(f"unknown goal fields: {', '.join(unknown)}")
        if not fields:
            return self.get_goal(goal_id)
        self.get_goal(goal_id)  # existence check
        sets: list[str] = []
        params: list[Any] = []
        for key, value in fields.items():
            sets.append(f"{key} = ?")
            params.append(json.dumps(dict(value)) if key in _JSON_GOAL_FIELDS else value)
        sets.append("updated_at = ?")
        params.append(to_iso(utcnow()))
        params.append(goal_id)
        with self._transaction() as conn:
            conn.execute(f"UPDATE goals SET {', '.join(sets)} WHERE id = ?", params)
        return self.get_goal(goal_id)

    def delete_goal(self, goal_id: str) -> None:
        with self._transaction() as conn:
            cursor = conn.execute("DELETE FROM goals WHERE id = ?", (goal_id,))
        if cursor.rowcount == 0:
            raise NotFoundError(f"goal {goal_id!r} not found")

    # --------------------------------------------------------------- subgoals

    def create_subgoal(
        self,
        *,
        goal_id: str,
        title: str,
        description: str = "",
        priority: int = 0,
        position: int = 0,
        paused: bool = False,
        depends_on: Sequence[str] | None = None,
        metadata: Mapping[str, Any] | None = None,
        subgoal_id: str | None = None,
    ) -> Subgoal:
        self.get_goal(goal_id)
        if not title or not title.strip():
            raise ValidationError("subgoal title must not be empty")
        subgoal_id = subgoal_id or new_id("sub")
        now = to_iso(utcnow())
        with self._transaction() as conn:
            conn.execute(
                """INSERT INTO subgoals (id, goal_id, title, description, status, priority, position,
                                          paused, depends_on, metadata, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    subgoal_id,
                    goal_id,
                    title.strip(),
                    description,
                    SubgoalStatus.PENDING,
                    priority,
                    position,
                    int(paused),
                    json.dumps(list(depends_on or [])),
                    json.dumps(dict(metadata or {})),
                    now,
                    now,
                ),
            )
        return self.get_subgoal(subgoal_id)

    def get_subgoal(self, subgoal_id: str) -> Subgoal:
        row = self._row("SELECT * FROM subgoals WHERE id = ?", (subgoal_id,))
        if row is None:
            raise NotFoundError(f"subgoal {subgoal_id!r} not found")
        return Subgoal.from_row(row)

    def list_subgoals(self, goal_id: str | None = None, *, limit: int = 500) -> list[Subgoal]:
        if goal_id is None:
            rows = self._rows("SELECT * FROM subgoals ORDER BY position ASC, created_at ASC LIMIT ?", (limit,))
        else:
            rows = self._rows(
                "SELECT * FROM subgoals WHERE goal_id = ? ORDER BY position ASC, created_at ASC LIMIT ?",
                (goal_id, limit),
            )
        return [Subgoal.from_row(row) for row in rows]

    def update_subgoal(self, subgoal_id: str, **fields: Any) -> Subgoal:
        allowed = {"title", "description", "status", "priority", "position", "paused", "depends_on", "metadata"}
        unknown = sorted(set(fields) - allowed)
        if unknown:
            raise ValidationError(f"unknown subgoal fields: {', '.join(unknown)}")
        if not fields:
            return self.get_subgoal(subgoal_id)
        self.get_subgoal(subgoal_id)
        sets: list[str] = []
        params: list[Any] = []
        for key, value in fields.items():
            sets.append(f"{key} = ?")
            params.append(json.dumps(list(value)) if key == "depends_on" else (json.dumps(dict(value)) if key == "metadata" else value))
        sets.append("updated_at = ?")
        params.append(to_iso(utcnow()))
        params.append(subgoal_id)
        with self._transaction() as conn:
            conn.execute(f"UPDATE subgoals SET {', '.join(sets)} WHERE id = ?", params)
        return self.get_subgoal(subgoal_id)

    def delete_subgoal(self, subgoal_id: str) -> None:
        with self._transaction() as conn:
            cursor = conn.execute("DELETE FROM subgoals WHERE id = ?", (subgoal_id,))
        if cursor.rowcount == 0:
            raise NotFoundError(f"subgoal {subgoal_id!r} not found")

    # ------------------------------------------------------------------ tasks

    def create_task(
        self,
        *,
        goal_id: str,
        title: str,
        prompt: str = "",
        subgoal_id: str | None = None,
        status: str = TaskStatus.PENDING.value,
        priority: int = 0,
        max_attempts: int = 5,
        paused: bool = False,
        executor: str = "codex",
        agent_role: str = "worker",
        workspace: str | None = None,
        model: str | None = None,
        sandbox: str = "workspace-write",
        scheduled_for: str | None = None,
        depends_on: Sequence[str] | None = None,
        metadata: Mapping[str, Any] | None = None,
        task_id: str | None = None,
    ) -> Task:
        self.get_goal(goal_id)
        if subgoal_id:
            self.get_subgoal(subgoal_id)
        if not title or not title.strip():
            raise ValidationError("task title must not be empty")
        depends_on = list(depends_on or [])
        self._check_dependencies_exist(depends_on)
        self._check_task_cycle(task_id, depends_on)
        task_id = task_id or new_id("task")
        now = to_iso(utcnow())
        with self._transaction() as conn:
            conn.execute(
                """INSERT INTO tasks (id, goal_id, subgoal_id, title, prompt, status, priority, attempts,
                                       max_attempts, paused, executor, agent_role, workspace, model, sandbox,
                                       scheduled_for, depends_on, last_error, result, metadata, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    task_id,
                    goal_id,
                    subgoal_id,
                    title.strip(),
                    prompt,
                    status,
                    priority,
                    0,
                    max_attempts,
                    int(paused),
                    executor,
                    agent_role,
                    workspace,
                    model,
                    sandbox,
                    scheduled_for,
                    json.dumps(depends_on),
                    None,
                    "{}",
                    json.dumps(dict(metadata or {})),
                    now,
                    now,
                ),
            )
        return self.get_task(task_id)

    def get_task(self, task_id: str) -> Task:
        row = self._row("SELECT * FROM tasks WHERE id = ?", (task_id,))
        if row is None:
            raise NotFoundError(f"task {task_id!r} not found")
        return Task.from_row(row)

    def list_tasks(
        self,
        *,
        goal_id: str | None = None,
        subgoal_id: str | None = None,
        status: str | None = None,
        limit: int = 500,
    ) -> list[Task]:
        clauses: list[str] = []
        params: list[Any] = []
        if goal_id is not None:
            clauses.append("goal_id = ?")
            params.append(goal_id)
        if subgoal_id is not None:
            clauses.append("subgoal_id = ?")
            params.append(subgoal_id)
        if status is not None:
            clauses.append("status = ?")
            params.append(status)
        sql = "SELECT * FROM tasks"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY priority DESC, created_at ASC LIMIT ?"
        params.append(limit)
        return [Task.from_row(row) for row in self._rows(sql, params)]

    def update_task(self, task_id: str, **fields: Any) -> Task:
        unknown = sorted(set(fields) - set(_TASK_FIELDS))
        if unknown:
            raise ValidationError(f"unknown task fields: {', '.join(unknown)}")
        if not fields:
            return self.get_task(task_id)
        task = self.get_task(task_id)
        new_status = fields.get("status")
        if new_status is not None and not task_transition_allowed(task.status, str(new_status)):
            raise ValidationError(f"illegal task transition {task.status} -> {new_status}")
        if "depends_on" in fields:
            depends = list(fields["depends_on"])
            if task_id in depends:
                raise ValidationError("a task cannot depend on itself")
            self._check_dependencies_exist(depends)
            self._check_task_cycle(task_id, depends)
        sets: list[str] = []
        params: list[Any] = []
        for key, value in fields.items():
            sets.append(f"{key} = ?")
            if key in _JSON_TASK_FIELDS:
                params.append(json.dumps(list(value) if key == "depends_on" else dict(value)))
            else:
                params.append(value)
        sets.append("updated_at = ?")
        params.append(to_iso(utcnow()))
        params.append(task_id)
        with self._transaction() as conn:
            conn.execute(f"UPDATE tasks SET {', '.join(sets)} WHERE id = ?", params)
        return self.get_task(task_id)

    def delete_task(self, task_id: str) -> None:
        with self._transaction() as conn:
            cursor = conn.execute("DELETE FROM tasks WHERE id = ?", (task_id,))
        if cursor.rowcount == 0:
            raise NotFoundError(f"task {task_id!r} not found")

    def _check_dependencies_exist(self, depends_on: Iterable[str]) -> None:
        for dep in depends_on:
            if self._row("SELECT id FROM tasks WHERE id = ?", (dep,)) is None:
                raise ValidationError(f"dependency {dep!r} does not exist")

    def _check_task_cycle(self, task_id: str | None, depends_on: Sequence[str]) -> None:
        """Depth-first reachability check: can ``task_id`` reach itself?"""
        if task_id is None:
            # Creation-time edges only connect to existing tasks, so a cycle
            # requires an edge back to the new id — impossible before insert.
            return
        seen: set[str] = set()
        stack = list(depends_on)
        while stack:
            current = stack.pop()
            if current == task_id:
                raise ValidationError(f"dependency cycle detected at {task_id!r}")
            if current in seen:
                continue
            seen.add(current)
            row = self._row("SELECT depends_on FROM tasks WHERE id = ?", (current,))
            if row is None:
                continue
            stack.extend(json.loads(row["depends_on"] or "[]"))

    # ------------------------------------------------------------------- runs

    def create_run(self, *, task_id: str, attempt: int, agent_id: str | None, worker: str | None) -> TaskRun:
        self.get_task(task_id)
        run_id = new_id("run")
        now = to_iso(utcnow())
        with self._transaction() as conn:
            conn.execute(
                """INSERT INTO runs (id, task_id, attempt, status, agent_id, worker, started_at, heartbeat_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (run_id, task_id, attempt, RunStatus.RUNNING.value, agent_id, worker, now, now),
            )
        return self.get_run(run_id)

    def get_run(self, run_id: str) -> TaskRun:
        row = self._row("SELECT * FROM runs WHERE id = ?", (run_id,))
        if row is None:
            raise NotFoundError(f"run {run_id!r} not found")
        return TaskRun.from_row(row)

    def list_runs(self, *, task_id: str | None = None, status: str | None = None, limit: int = 200) -> list[TaskRun]:
        clauses: list[str] = []
        params: list[Any] = []
        if task_id is not None:
            clauses.append("task_id = ?")
            params.append(task_id)
        if status is not None:
            clauses.append("status = ?")
            params.append(status)
        sql = "SELECT * FROM runs"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY started_at DESC LIMIT ?"
        params.append(limit)
        return [TaskRun.from_row(row) for row in self._rows(sql, params)]

    def update_run(self, run_id: str, **fields: Any) -> TaskRun:
        allowed = {
            "status",
            "agent_id",
            "worker",
            "codex_thread_id",
            "cancel_requested",
            "usage",
            "error",
            "log_excerpt",
            "finished_at",
            "heartbeat_at",
        }
        unknown = sorted(set(fields) - allowed)
        if unknown:
            raise ValidationError(f"unknown run fields: {', '.join(unknown)}")
        if not fields:
            return self.get_run(run_id)
        sets: list[str] = []
        params: list[Any] = []
        for key, value in fields.items():
            sets.append(f"{key} = ?")
            params.append(json.dumps(dict(value)) if key == "usage" else value)
        if "heartbeat_at" not in fields:
            sets.append("heartbeat_at = ?")
            params.append(to_iso(utcnow()))
        params.append(run_id)
        with self._transaction() as conn:
            conn.execute(f"UPDATE runs SET {', '.join(sets)} WHERE id = ?", params)
        return self.get_run(run_id)

    def finish_run(
        self,
        run_id: str,
        *,
        status: str,
        error: str | None = None,
        usage: Mapping[str, Any] | None = None,
        log_excerpt: str | None = None,
        codex_thread_id: str | None = None,
    ) -> TaskRun:
        fields: dict[str, Any] = {"status": status, "finished_at": to_iso(utcnow())}
        if error is not None:
            fields["error"] = error
        if usage is not None:
            fields["usage"] = dict(usage)
        if log_excerpt is not None:
            fields["log_excerpt"] = log_excerpt
        if codex_thread_id is not None:
            fields["codex_thread_id"] = codex_thread_id
        return self.update_run(run_id, **fields)

    def request_run_cancel(self, run_id: str) -> TaskRun:
        return self.update_run(run_id, cancel_requested=True)

    def active_run_count(self) -> int:
        row = self._row("SELECT COUNT(*) AS n FROM runs WHERE status = ?", (RunStatus.RUNNING.value,))
        return int(row["n"]) if row else 0

    def stale_runs(self, cutoff_iso: str) -> list[TaskRun]:
        rows = self._rows(
            "SELECT * FROM runs WHERE status = ? AND heartbeat_at < ? ORDER BY started_at ASC",
            (RunStatus.RUNNING.value, cutoff_iso),
        )
        return [TaskRun.from_row(row) for row in rows]

    # ---------------------------------------------------------------- claiming

    def ready_tasks(self, *, limit: int = 50, roles: Sequence[str] | None = None) -> list[Task]:
        """Tasks that *would* be claimable now (for the dashboard and tests)."""
        rows = self._rows(
            """SELECT t.* FROM tasks t
               WHERE t.status = 'pending' AND t.paused = 0
                 AND (t.scheduled_for IS NULL OR t.scheduled_for <= ?)
                 AND NOT EXISTS (
                       SELECT 1 FROM json_each(t.depends_on) AS d
                       JOIN tasks dep ON dep.id = d.value
                       WHERE dep.status != 'succeeded')
                 AND NOT EXISTS (
                       SELECT 1 FROM goals g WHERE g.id = t.goal_id AND (g.paused = 1 OR g.status = 'cancelled'))
               ORDER BY t.priority DESC, t.created_at ASC
               LIMIT ?""",
            (to_iso(utcnow()), limit),
        )
        tasks = [Task.from_row(row) for row in rows]
        if roles:
            tasks = [task for task in tasks if task.agent_role in roles]
        return tasks

    def claim_next_task(
        self,
        *,
        worker: str,
        agent_id: str | None,
        roles: Sequence[str] | None = None,
        max_active_runs: int | None = None,
    ) -> Claimed | None:
        """Atomically claim the highest-priority ready task and open its run.

        Returns the merged task+run record or ``None`` when nothing is
        claimable. Safe across threads and processes: the write transaction
        serializes claimers.
        """
        roles = list(roles or [])
        now = to_iso(utcnow())
        with self._transaction() as conn:
            candidate_sql = """SELECT t.id FROM tasks t
                WHERE t.status = 'pending' AND t.paused = 0
                  AND (t.scheduled_for IS NULL OR t.scheduled_for <= ?)
                  AND NOT EXISTS (
                        SELECT 1 FROM json_each(t.depends_on) AS d
                        JOIN tasks dep ON dep.id = d.value
                        WHERE dep.status != 'succeeded')
                  AND NOT EXISTS (
                        SELECT 1 FROM goals g
                        WHERE g.id = t.goal_id AND (g.paused = 1 OR g.status = 'cancelled'))"""
            params: list[Any] = [now]
            if roles:
                placeholders = ",".join("?" for _ in roles)
                candidate_sql += f" AND t.agent_role IN ({placeholders})"
                params.extend(roles)
            candidate_sql += " ORDER BY t.priority DESC, t.created_at ASC LIMIT 1"
            row = conn.execute(candidate_sql, params).fetchone()
            if row is None:
                return None
            if max_active_runs is not None:
                active = conn.execute(
                    "SELECT COUNT(*) AS n FROM runs WHERE status = ?", (RunStatus.RUNNING.value,)
                ).fetchone()["n"]
                if active >= max_active_runs:
                    return None
            task_id = row["id"]
            attempt = (
                conn.execute("SELECT MAX(attempt) AS m FROM runs WHERE task_id = ?", (task_id,)).fetchone()["m"] or 0
            ) + 1
            task_row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
            if (
                task_row["attempts"] + 1 > task_row["max_attempts"]
            ):  # defensive; runner also refuses to exceed
                conn.execute(
                    "UPDATE tasks SET status = ?, last_error = ?, updated_at = ? WHERE id = ?",
                    (TaskStatus.FAILED.value, "max attempts reached before claim", now, task_id),
                )
                return None
            conn.execute(
                "UPDATE tasks SET status = ?, attempts = attempts + 1, updated_at = ? WHERE id = ?",
                (TaskStatus.RUNNING.value, now, task_id),
            )
            run_id = new_id("run")
            conn.execute(
                """INSERT INTO runs (id, task_id, attempt, status, agent_id, worker, started_at, heartbeat_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (run_id, task_id, attempt, RunStatus.RUNNING.value, agent_id, worker, now, now),
            )
            refreshed = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
            run_row = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
        return Claimed(task=Task.from_row(refreshed), run=TaskRun.from_row(run_row))

    # ----------------------------------------------------------------- agents

    def register_agent(
        self,
        *,
        name: str,
        roles: Sequence[str] | None = None,
        pid: int | None = None,
        capacity: int = 1,
        delegated_by: str | None = None,
        config: Mapping[str, Any] | None = None,
    ) -> AgentRecord:
        """Insert or refresh an agent row (idempotent by unique name)."""
        if not name or not name.strip():
            raise ValidationError("agent name must not be empty")
        now = to_iso(utcnow())
        with self._transaction() as conn:
            conn.execute(
                """INSERT INTO agents (id, name, roles, status, pid, capacity, config, last_heartbeat,
                                       created_at, updated_at, delegated_by)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(name) DO UPDATE SET
                       roles = excluded.roles,
                       status = excluded.status,
                       pid = excluded.pid,
                       capacity = excluded.capacity,
                       config = excluded.config,
                       delegated_by = excluded.delegated_by,
                       last_heartbeat = excluded.last_heartbeat,
                       updated_at = excluded.updated_at""",
                (
                    new_id("agt"),
                    name.strip(),
                    json.dumps(list(roles or [])),
                    "idle",
                    pid,
                    capacity,
                    json.dumps(dict(config or {})),
                    now,
                    now,
                    now,
                    delegated_by,
                ),
            )
        return self.get_agent_by_name(name)

    def get_agent_by_name(self, name: str) -> AgentRecord:
        row = self._row("SELECT * FROM agents WHERE name = ?", (name,))
        if row is None:
            raise NotFoundError(f"agent {name!r} not found")
        return AgentRecord.from_row(row)

    def list_agents(self, *, limit: int = 200) -> list[AgentRecord]:
        rows = self._rows("SELECT * FROM agents ORDER BY name ASC LIMIT ?", (limit,))
        return [AgentRecord.from_row(row) for row in rows]

    def update_agent(self, agent_id: str, **fields: Any) -> AgentRecord:
        allowed = {
            "name",
            "roles",
            "status",
            "pid",
            "capacity",
            "config",
            "current_task_id",
            "delegated_by",
            "last_heartbeat",
        }
        unknown = sorted(set(fields) - allowed)
        if unknown:
            raise ValidationError(f"unknown agent fields: {', '.join(unknown)}")
        if not fields:
            return self.get_agent(agent_id)
        sets: list[str] = []
        params: list[Any] = []
        for key, value in fields.items():
            sets.append(f"{key} = ?")
            if key in ("roles", "config"):
                params.append(json.dumps(list(value) if key == "roles" else dict(value)))
            else:
                params.append(value)
        sets.append("updated_at = ?")
        params.append(to_iso(utcnow()))
        params.append(agent_id)
        with self._transaction() as conn:
            cursor = conn.execute(f"UPDATE agents SET {', '.join(sets)} WHERE id = ?", params)
        if cursor.rowcount == 0:
            raise NotFoundError(f"agent {agent_id!r} not found")
        return self.get_agent(agent_id)

    def get_agent(self, agent_id: str) -> AgentRecord:
        row = self._row("SELECT * FROM agents WHERE id = ?", (agent_id,))
        if row is None:
            raise NotFoundError(f"agent {agent_id!r} not found")
        return AgentRecord.from_row(row)

    def delete_agent(self, agent_id: str) -> None:
        with self._transaction() as conn:
            cursor = conn.execute("DELETE FROM agents WHERE id = ?", (agent_id,))
        if cursor.rowcount == 0:
            raise NotFoundError(f"agent {agent_id!r} not found")

    def agent_heartbeat(self, agent_id: str, *, current_task_id: str | None = None) -> AgentRecord:
        fields: dict[str, Any] = {"status": "busy" if current_task_id else "idle", "current_task_id": current_task_id}
        return self.update_agent(agent_id, **fields)

    # ----------------------------------------------------------------- events

    def append_event(
        self,
        *,
        type: str,
        entity: str,
        entity_id: str | None = None,
        level: str = "info",
        payload: Mapping[str, Any] | None = None,
    ) -> EventRecord:
        if not type or not entity:
            raise ValidationError("event type and entity are required")
        with self._transaction() as conn:
            cursor = conn.execute(
                "INSERT INTO events (ts, type, entity, entity_id, level, payload) VALUES (?, ?, ?, ?, ?, ?)",
                (to_iso(utcnow()), type, entity, entity_id, level, json.dumps(dict(payload or {}))),
            )
            event_id = cursor.lastrowid
        row = self._row("SELECT * FROM events WHERE id = ?", (event_id,))
        assert row is not None
        return EventRecord.from_row(row)

    def list_events(self, *, since_id: int = 0, limit: int = 200, entity: str | None = None) -> list[EventRecord]:
        sql = "SELECT * FROM events WHERE id > ?"
        params: list[Any] = [since_id]
        if entity is not None:
            sql += " AND entity = ?"
            params.append(entity)
        sql += " ORDER BY id ASC LIMIT ?"
        params.append(limit)
        return [EventRecord.from_row(row) for row in self._rows(sql, params)]

    def prune_events(self, retention: int) -> int:
        with self._transaction() as conn:
            cursor = conn.execute(
                """DELETE FROM events WHERE id NOT IN (
                       SELECT id FROM events ORDER BY id DESC LIMIT ?)""",
                (retention,),
            )
        return cursor.rowcount

    # ------------------------------------------------------------ checkpoints

    def save_checkpoint(
        self, *, task_id: str, run_id: str | None, kind: str, data: Mapping[str, Any]
    ) -> Checkpoint:
        if not kind:
            raise ValidationError("checkpoint kind is required")
        checkpoint_id = new_id("ckpt")
        with self._transaction() as conn:
            conn.execute(
                "INSERT INTO checkpoints (id, task_id, run_id, kind, data, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (checkpoint_id, task_id, run_id, kind, json.dumps(dict(data)), to_iso(utcnow())),
            )
        row = self._row("SELECT * FROM checkpoints WHERE id = ?", (checkpoint_id,))
        assert row is not None
        return Checkpoint.from_row(row)

    def latest_checkpoint(self, task_id: str, *, kind: str | None = None) -> Checkpoint | None:
        if kind is None:
            row = self._row(
                "SELECT * FROM checkpoints WHERE task_id = ? ORDER BY created_at DESC, rowid DESC LIMIT 1",
                (task_id,),
            )
        else:
            row = self._row(
                "SELECT * FROM checkpoints WHERE task_id = ? AND kind = ? ORDER BY created_at DESC, rowid DESC LIMIT 1",
                (task_id, kind),
            )
        return Checkpoint.from_row(row) if row else None

    def list_checkpoints(self, task_id: str, *, limit: int = 50) -> list[Checkpoint]:
        rows = self._rows(
            "SELECT * FROM checkpoints WHERE task_id = ? ORDER BY created_at DESC, rowid DESC LIMIT ?",
            (task_id, limit),
        )
        return [Checkpoint.from_row(row) for row in rows]

    # -------------------------------------------------------------- schedules

    def create_schedule(
        self,
        *,
        name: str,
        cron: str,
        prompt: str,
        goal_template: Mapping[str, Any] | None = None,
        next_run_at: str | None = None,
        schedule_id: str | None = None,
    ) -> Schedule:
        from ..cron_parse import parse_cron  # local import keeps startup lean

        parse_cron(cron)  # validate eagerly
        if not name or not name.strip():
            raise ValidationError("schedule name must not be empty")
        schedule_id = schedule_id or new_id("sch")
        now = to_iso(utcnow())
        with self._transaction() as conn:
            try:
                conn.execute(
                    """INSERT INTO schedules (id, name, cron, prompt, goal_template, enabled, next_run_at,
                                              created_at, updated_at)
                       VALUES (?, ?, ?, ?, ?, 1, ?, ?, ?)""",
                    (
                        schedule_id,
                        name.strip(),
                        cron,
                        prompt,
                        json.dumps(dict(goal_template or {})),
                        next_run_at,
                        now,
                        now,
                    ),
                )
            except sqlite3.IntegrityError as exc:
                raise ConflictError(f"schedule name {name!r} already exists") from exc
        return self.get_schedule(schedule_id)

    def get_schedule(self, schedule_id: str) -> Schedule:
        row = self._row("SELECT * FROM schedules WHERE id = ?", (schedule_id,))
        if row is None:
            raise NotFoundError(f"schedule {schedule_id!r} not found")
        return Schedule.from_row(row)

    def get_schedule_by_name(self, name: str) -> Schedule:
        row = self._row("SELECT * FROM schedules WHERE name = ?", (name,))
        if row is None:
            raise NotFoundError(f"schedule {name!r} not found")
        return Schedule.from_row(row)

    def list_schedules(self, *, limit: int = 200) -> list[Schedule]:
        rows = self._rows("SELECT * FROM schedules ORDER BY name ASC LIMIT ?", (limit,))
        return [Schedule.from_row(row) for row in rows]

    def update_schedule(self, schedule_id: str, **fields: Any) -> Schedule:
        allowed = {"name", "cron", "prompt", "goal_template", "enabled", "last_run_at", "next_run_at"}
        unknown = sorted(set(fields) - allowed)
        if unknown:
            raise ValidationError(f"unknown schedule fields: {', '.join(unknown)}")
        if not fields:
            return self.get_schedule(schedule_id)
        sets: list[str] = []
        params: list[Any] = []
        for key, value in fields.items():
            sets.append(f"{key} = ?")
            params.append(int(value) if key == "enabled" else (json.dumps(dict(value)) if key == "goal_template" else value))
        sets.append("updated_at = ?")
        params.append(to_iso(utcnow()))
        params.append(schedule_id)
        with self._transaction() as conn:
            conn.execute(f"UPDATE schedules SET {', '.join(sets)} WHERE id = ?", params)
        return self.get_schedule(schedule_id)

    def delete_schedule(self, schedule_id: str) -> None:
        with self._transaction() as conn:
            cursor = conn.execute("DELETE FROM schedules WHERE id = ?", (schedule_id,))
        if cursor.rowcount == 0:
            raise NotFoundError(f"schedule {schedule_id!r} not found")

    def due_schedules(self, now_iso: str) -> list[Schedule]:
        rows = self._rows(
            "SELECT * FROM schedules WHERE enabled = 1 AND next_run_at IS NOT NULL AND next_run_at <= ?",
            (now_iso,),
        )
        return [Schedule.from_row(row) for row in rows]

    # ------------------------------------------------------------------ usage

    def usage_since(self, since_iso: str) -> dict[str, int]:
        """Aggregate token usage and run counts for finished runs since a time."""
        row = self._row(
            """SELECT
                 COALESCE(SUM(CAST(json_extract(usage, '$.input_tokens') AS INTEGER)), 0) AS input_tokens,
                 COALESCE(SUM(CAST(json_extract(usage, '$.output_tokens') AS INTEGER)), 0) AS output_tokens,
                 COUNT(*) AS runs
               FROM runs
               WHERE finished_at IS NOT NULL AND finished_at >= ?""",
            (since_iso,),
        )
        assert row is not None
        return {
            "input_tokens": int(row["input_tokens"]),
            "output_tokens": int(row["output_tokens"]),
            "total_tokens": int(row["input_tokens"]) + int(row["output_tokens"]),
            "runs": int(row["runs"]),
        }

    def succeeded_runs_since(self, since_iso: str) -> int:
        row = self._row(
            "SELECT COUNT(*) AS n FROM runs WHERE status = ? AND finished_at >= ?",
            (RunStatus.SUCCEEDED.value, since_iso),
        )
        return int(row["n"]) if row else 0

    # ------------------------------------------------------------------ stats

    def stats(self) -> dict[str, Any]:
        counts: dict[str, int] = {}
        for table, key in (
            ("goals", "goals"),
            ("subgoals", "subgoals"),
            ("tasks", "tasks"),
            ("runs", "runs"),
            ("agents", "agents"),
            ("events", "events"),
            ("schedules", "schedules"),
        ):
            row = self._row(f"SELECT COUNT(*) AS n FROM {table}")
            counts[key] = int(row["n"]) if row else 0
        for status in ("pending", "ready", "running", "succeeded", "failed", "cancelled"):
            row = self._row("SELECT COUNT(*) AS n FROM tasks WHERE status = ?", (status,))
            counts[f"tasks_{status}"] = int(row["n"]) if row else 0
        return counts