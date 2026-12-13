"""Prefixed, collision-resistant identifiers for persisted entities."""

from __future__ import annotations

import secrets

# Short prefixes keep CLI output readable: goal_9f3c2ab1d4e5.
_PREFIXES = ("goal", "sub", "task", "run", "agt", "sch", "evt", "ckpt")


def new_id(prefix: str) -> str:
    """Return a new id like ``task_4f2a9c1b7d3e`` (16 bytes of randomness)."""
    if prefix not in _PREFIXES:
        raise ValueError(f"unknown id prefix: {prefix!r}")
    return f"{prefix}_{secrets.token_hex(8)}"


def is_valid(prefix: str, value: str) -> bool:
    """Shape check for an id, used by the CLI before hitting the store."""
    return bool(value) and value.startswith(f"{prefix}_") and len(value) == len(prefix) + 17