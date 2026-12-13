"""System health checks behind ``codex-orchestrator doctor``.

Each check never raises: it degrades to an ``error`` outcome with the reason,
so a broken install still produces a complete diagnostic report.
"""

from __future__ import annotations

import importlib.util
import shutil
import subprocess
from dataclasses import dataclass
from enum import StrEnum


class HealthStatus(StrEnum):
    OK = "ok"
    WARNING = "warning"
    ERROR = "error"


@dataclass(frozen=True)
class CheckOutcome:
    name: str
    status: HealthStatus
    detail: str = ""

    @property
    def ok(self) -> bool:
        return self.status == HealthStatus.OK


class HealthChecker:
    """Runs the real probes: database, codex binary, SDK, auth, disk, backlog."""

    def __init__(self, config, store=None) -> None:
        self._config = config
        self._store = store

    def run_all(self) -> list[CheckOutcome]:
        return [
            self.check_database(),
            self.check_home_writable(),
            self.check_codex_binary(),
            self.check_codex_sdk(),
            self.check_codex_auth(),
            self.check_backlog(),
        ]

    def check_database(self) -> CheckOutcome:
        if self._store is None:
            return CheckOutcome("database", HealthStatus.WARNING, "store not connected (skipped)")
        try:
            stats = self._store.stats()
            return CheckOutcome(
                "database", HealthStatus.OK, f"{self._config.core.db_path} ({stats['tasks']} tasks)"
            )
        except Exception as exc:
            return CheckOutcome("database", HealthStatus.ERROR, str(exc))

    def check_home_writable(self) -> CheckOutcome:
        home = self._config.core.home
        try:
            home.mkdir(parents=True, exist_ok=True)
            probe = home / ".write-probe"
            probe.write_text("probe", encoding="utf-8")
            probe.unlink()
            return CheckOutcome("home", HealthStatus.OK, f"writable: {home}")
        except OSError as exc:
            return CheckOutcome("home", HealthStatus.ERROR, str(exc))

    def check_codex_binary(self) -> CheckOutcome:
        binary = self._config.codex.binary
        found = shutil.which(binary)
        if found is None:
            return CheckOutcome("codex-binary", HealthStatus.WARNING, f"{binary!r} not found on PATH")
        try:
            completed = subprocess.run(
                [found, "--version"], capture_output=True, text=True, timeout=60, check=False
            )
            version = (completed.stdout or completed.stderr).strip().splitlines()[0]
            return CheckOutcome("codex-binary", HealthStatus.OK, f"{found} ({version})")
        except (OSError, subprocess.SubprocessError) as exc:
            return CheckOutcome("codex-binary", HealthStatus.WARNING, f"{found} present but --version failed: {exc}")

    def check_codex_sdk(self) -> CheckOutcome:
        spec = importlib.util.find_spec("openai_codex")
        if spec is None:
            return CheckOutcome(
                "codex-sdk",
                HealthStatus.WARNING,
                "openai-codex not installed; install with: pip install openai-codex",
            )
        try:
            from openai_codex import __version__ as sdk_version  # type: ignore[attr-defined]

            return CheckOutcome("codex-sdk", HealthStatus.OK, f"openai-codex {sdk_version}")
        except Exception:
            return CheckOutcome("codex-sdk", HealthStatus.OK, "openai-codex importable")

    def check_codex_auth(self) -> CheckOutcome:
        binary = shutil.which(self._config.codex.binary)
        if binary is None:
            return CheckOutcome("codex-auth", HealthStatus.WARNING, "codex binary not found; cannot probe auth")
        try:
            completed = subprocess.run(
                [binary, "login", "status"], capture_output=True, text=True, timeout=60, check=False
            )
        except (OSError, subprocess.SubprocessError) as exc:
            return CheckOutcome("codex-auth", HealthStatus.WARNING, f"auth probe failed: {exc}")
        output = (completed.stdout + completed.stderr).strip()
        if completed.returncode == 0 and output:
            return CheckOutcome("codex-auth", HealthStatus.OK, output.splitlines()[0])
        return CheckOutcome(
            "codex-auth", HealthStatus.WARNING, "not logged in: run `codex login` or set OPENAI_API_KEY"
        )

    def check_backlog(self) -> CheckOutcome:
        if self._store is None:
            return CheckOutcome("backlog", HealthStatus.WARNING, "store not connected (skipped)")
        stats = self._store.stats()
        pending = stats["tasks_pending"] + stats["tasks_ready"]
        stale = len(self._store.stale_runs("9999-12-31T00:00:00+00:00"))
        detail = f"{pending} pending/ready, {stats['tasks_running']} running"
        if stale:
            return CheckOutcome("backlog", HealthStatus.WARNING, f"{detail}; {stale} stale runs")
        return CheckOutcome("backlog", HealthStatus.OK, detail)


def summarize(outcomes: list[CheckOutcome]) -> str:
    """One-line summary for the CLI: the worst status wins."""
    if any(outcome.status == HealthStatus.ERROR for outcome in outcomes):
        return "unhealthy"
    if any(outcome.status == HealthStatus.WARNING for outcome in outcomes):
        return "degraded"
    return "healthy"