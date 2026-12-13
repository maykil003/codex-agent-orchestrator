"""Exception hierarchy for the orchestrator.

One base error plus narrow subclasses so callers (CLI, dashboard, workers) can
react to failure classes without string matching.
"""

from __future__ import annotations


class OrchestratorError(Exception):
    """Base class for every error raised by this package."""


class ConfigError(OrchestratorError):
    """Configuration is missing, malformed, or fails validation."""


class StorageError(OrchestratorError):
    """The SQLite store failed an operation."""


class NotFoundError(StorageError):
    """The requested entity does not exist."""


class ConflictError(StorageError):
    """A uniqueness or invariant constraint was violated."""


class ValidationError(OrchestratorError):
    """Input (goal, task, dependency graph) is structurally invalid."""


class DependencyCycleError(ValidationError):
    """The task dependency graph contains a cycle."""


class SecurityError(OrchestratorError):
    """A workspace, permission, or sandbox policy violation."""


class QuotaExceededError(OrchestratorError):
    """A concurrency, token, or rate quota blocked the work."""


class ExecutorError(OrchestratorError):
    """A task executor failed. Carries the failing identifiers for the record."""

    def __init__(self, message: str, *, task_id: str | None = None, run_id: str | None = None) -> None:
        super().__init__(message)
        self.task_id = task_id
        self.run_id = run_id


class CancelledError(ExecutorError):
    """The run was cancelled by the user before completion."""


class CodexError(ExecutorError):
    """The Codex SDK / app-server layer failed."""


class CodexNotAvailableError(CodexError):
    """The official Codex SDK or the codex binary is not usable."""