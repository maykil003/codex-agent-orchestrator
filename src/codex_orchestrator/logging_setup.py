"""Logging: stderr for humans, a rotating file inside the orchestrator home.

The file handler never rotates past two files (50 MB total budget) so a
long-running daemon cannot fill the disk.
"""

from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path

from .config import OrchestratorConfig

_FORMAT = "%(asctime)s %(levelname)-8s %(name)s %(message)s"
_DATEFMT = "%Y-%m-%dT%H:%M:%S%z"
_MAX_BYTES = 25 * 1024 * 1024
_BACKUPS = 1


def configure_logging(config: OrchestratorConfig) -> logging.Logger:
    """Configure and return the package logger (idempotent per process)."""
    logger = logging.getLogger("codex_orchestrator")
    level = getattr(logging, config.logging.level, logging.INFO)
    logger.setLevel(level)
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        handler.close()

    stream = logging.StreamHandler()
    stream.setFormatter(logging.Formatter(_FORMAT, datefmt=_DATEFMT))
    logger.addHandler(stream)

    log_path = Path(config.logging.file)
    if not log_path.is_absolute():
        log_path = config.core.home / log_path
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        file_handler = RotatingFileHandler(log_path, maxBytes=_MAX_BYTES, backupCount=_BACKUPS, encoding="utf-8")
    except OSError:
        # A read-only home must not break startup; stderr logging still works.
        logger.addHandler(logging.NullHandler())
        return logger
    file_handler.setFormatter(logging.Formatter(_FORMAT, datefmt=_DATEFMT))
    logger.addHandler(file_handler)
    return logger