"""Security: secret redaction and the workspace permission guard.

Two independent mechanisms:

* :func:`redact` scrubs secret-looking substrings from anything that may reach
  a log, an event payload, or the dashboard. Defence in depth for the case
  where a model echoes a credential.
* :class:`WorkspaceGuard` confines task workspaces. An explicit workspace must
  live under a configured allowed root; the default workspace always lives
  under the orchestrator home. Symlink escapes are resolved and rejected.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .errors import SecurityError

# Ordered, deliberately conservative patterns. Each replacement is idempotent.
_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"sk-[A-Za-z0-9_\-]{8,}"), "sk-***REDACTED***"),
    (re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{16,}"), "gh***REDACTED***"),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}"), "github_pat_***REDACTED***"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "AKIA***REDACTED***"),
    (re.compile(r"\bxox[abprs]-[A-Za-z0-9\-]{10,}"), "xox***REDACTED***"),
    (re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._\-]{10,}"), "Bearer ***REDACTED***"),
    (re.compile(r"(?i)\b(api[_-]?key|apikey|secret|token|password|passwd|pwd)\b\s*[:=]\s*[\"']?[^\s\"']{6,}"),
     r"\1=***REDACTED***"),
    (re.compile(r"(?i)\bAuthorization\s*:\s*\S+.*"), "Authorization: ***REDACTED***"),
)


def redact(text: str) -> str:
    """Replace every secret-looking substring with a redaction marker."""
    if not text:
        return text
    for pattern, replacement in _SECRET_PATTERNS:
        text = pattern.sub(replacement, text)
    return text


def redact_mapping(value: Mapping[str, Any]) -> dict[str, Any]:
    """Deep-redact string leaves of a mapping (event payloads are mappings)."""
    result: dict[str, Any] = {}
    for key, item in value.items():
        result[str(key)] = _redact_value(item)
    return result


def _redact_value(value: Any) -> Any:
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, Mapping):
        return {str(key): _redact_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_redact_value(item) for item in value]
    return value


@dataclass(frozen=True)
class WorkspaceDecision:
    path: Path
    created: bool
    source: str  # "task" | "default"


class WorkspaceGuard:
    """Confines task workspaces to allowed roots and rejects escapes."""

    def __init__(self, allowed_roots: Iterable[str], home: Path) -> None:
        self._allowed_roots: tuple[Path, ...] = tuple(
            Path(root).expanduser().resolve() for root in allowed_roots if root
        )
        self._home = Path(home).resolve()

    @property
    def allowed_roots(self) -> tuple[Path, ...]:
        return self._allowed_roots

    def _is_within(self, candidate: Path, root: Path) -> bool:
        return candidate == root or root in candidate.parents

    def resolve(self, relative_or_absolute: str | None, task_id: str, *, create: bool = True) -> WorkspaceDecision:
        """Resolve (and optionally create) the workspace directory for a task."""
        if relative_or_absolute:
            candidate = Path(relative_or_absolute).expanduser()
            if not candidate.is_absolute():
                base = self._allowed_roots[0] if self._allowed_roots else self._home / "workspaces"
                candidate = base / candidate
            resolved = Path(self._no_symlink_escape(candidate))
            if self._allowed_roots and not any(self._is_within(resolved, root) for root in self._allowed_roots):
                raise SecurityError(
                    f"workspace {resolved} is outside the allowed roots: "
                    f"{', '.join(str(root) for root in self._allowed_roots)}"
                )
            source = "task"
        else:
            resolved = self._home / "workspaces" / task_id
            source = "default"
        exists = resolved.exists()
        if create and not exists:
            resolved.mkdir(parents=True, exist_ok=True)
        return WorkspaceDecision(path=resolved, created=not exists, source=source)

    def _no_symlink_escape(self, candidate: Path) -> Path:
        """Resolve symlinks; a path that escapes its root cannot be laundered."""
        if ".." in candidate.parts:
            raise SecurityError(f"workspace path must not contain '..': {candidate}")
        try:
            resolved = candidate.resolve(strict=False)
        except OSError as exc:  # pragma: no cover - platform dependent
            raise SecurityError(f"workspace path cannot be resolved: {candidate}: {exc}") from exc
        for root in (*self._allowed_roots, self._home):
            if self._is_within(candidate, root) and not self._is_within(resolved, root):
                raise SecurityError(f"workspace symlink escapes its root: {candidate} -> {resolved}")
        return resolved