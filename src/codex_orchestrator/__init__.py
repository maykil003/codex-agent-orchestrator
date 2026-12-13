"""codex_orchestrator: goal-driven orchestration for OpenAI Codex agents.

The package is a narrow facade: heavy submodules (CLI, dashboard, SDK glue) are
imported lazily so ``import codex_orchestrator`` stays cheap.
"""

from __future__ import annotations

from .__about__ import __version__
from .errors import (
    CancelledError,
    CodexError,
    CodexNotAvailableError,
    ConfigError,
    DependencyCycleError,
    ExecutorError,
    NotFoundError,
    OrchestratorError,
    QuotaExceededError,
    SecurityError,
    StorageError,
    ValidationError,
)

__all__ = [
    "CancelledError",
    "CodexError",
    "CodexNotAvailableError",
    "ConfigError",
    "DependencyCycleError",
    "ExecutorError",
    "NotFoundError",
    "Orchestrator",
    "OrchestratorError",
    "QuotaExceededError",
    "SecurityError",
    "StorageError",
    "ValidationError",
    "__version__",
    "load_config",
]


def __getattr__(name: str):  # pragma: no cover - lazy facade
    if name == "Orchestrator":
        from .orchestrator import Orchestrator

        return Orchestrator
    if name == "load_config":
        from .config import load_config

        return load_config
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")