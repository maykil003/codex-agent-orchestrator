"""The plugin system: extend the orchestrator without touching the core.

Two discovery paths, both explicit:

* ``[plugins] paths`` in ``orchestrator.toml`` — local ``.py`` files or
  directories, imported by path. The Git-friendly way to add plugins in-tree
  (see ``examples/plugins/shell_executor.py``).
* the ``codex_orchestrator.plugins`` entry-point group — for installed
  distributions.

A plugin module exposes ``register(ctx)`` (or a class subclassing
:class:`OrchestratorPlugin` with a ``register`` classmethod). The context hands
over the pieces a plugin may legitimately use: the registry for new executors,
the event bus, and the store. Plugins never receive the worker pool directly;
they communicate through events, which keeps ordering and lifecycle honest.
"""

from __future__ import annotations

import importlib.util
import inspect
import logging
import sys
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .errors import ConfigError
from .events import EventBus

logger = logging.getLogger("codex_orchestrator.plugins")

PLUGIN_ENTRY_POINT_GROUP = "codex_orchestrator.plugins"


@dataclass
class PluginContext:
    """What a plugin may touch at registration time."""

    config: Any
    store: Any
    events: EventBus
    register_executor: Callable[[Any], None]
    log: logging.Logger = field(default_factory=lambda: logger)


class OrchestratorPlugin:
    """Base class for object-style plugins."""

    name: str = "plugin"

    @classmethod
    def register(cls, ctx: PluginContext) -> None:  # pragma: no cover - interface
        raise NotImplementedError


def _load_module(path: Path):
    module_name = f"codex_orchestrator_plugin_{path.stem}"
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:
        raise ConfigError(f"cannot load plugin {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


def _register_from(module: Any, ctx: PluginContext, source: str) -> str | None:
    register = getattr(module, "register", None)
    if register is None and hasattr(module, "Plugin"):
        register = module.Plugin.register
    if register is None or not callable(register):
        raise ConfigError(f"{source} exposes neither register() nor a Plugin class")
    register(ctx)
    plugin_class = getattr(module, "Plugin", None)
    name = (
        getattr(module, "PLUGIN_NAME", None)
        or getattr(plugin_class, "name", None)
        or source
    )
    return str(name)


class PluginManager:
    """Loads configured plugins and keeps their names for diagnostics."""

    def __init__(self, ctx: PluginContext) -> None:
        self._ctx = ctx
        self._loaded: list[str] = []

    @property
    def loaded(self) -> list[str]:
        return list(self._loaded)

    def load_paths(self, paths: Iterable[str]) -> list[str]:
        for raw in paths:
            path = Path(raw).expanduser()
            if not path.is_absolute():
                path = (self._ctx.config.core.home / path).resolve()
            if path.is_dir():
                for child in sorted(path.glob("*.py")):
                    if child.name.startswith("_"):
                        continue
                    self._load_one(child)
            elif path.is_file():
                self._load_one(path)
            else:
                raise ConfigError(f"plugin path not found: {path}")
        return self._loaded

    def load_entry_points(self) -> list[str]:
        """Load installed distributions that advertise the entry-point group."""
        try:
            from importlib.metadata import entry_points

            eps = entry_points(group=PLUGIN_ENTRY_POINT_GROUP)
        except Exception as exc:
            logger.debug("entry point discovery failed: %s", exc)
            return self._loaded
        for entry_point in eps:
            try:
                loaded = entry_point.load()
            except Exception as exc:
                logger.warning("plugin %s failed to load: %s", entry_point.name, exc)
                continue
            try:
                if inspect.isclass(loaded) and issubclass(loaded, OrchestratorPlugin):
                    loaded.register(self._ctx)
                elif callable(loaded):
                    loaded(self._ctx)
                else:
                    raise ConfigError(f"entry point {entry_point.name} is not callable")
                self._loaded.append(entry_point.name)
            except Exception as exc:
                logger.warning("plugin %s failed to register: %s", entry_point.name, exc)
        return self._loaded

    def load_all(self) -> list[str]:
        self.load_paths(getattr(self._ctx.config, "plugin_paths", ()))
        self.load_entry_points()
        return self._loaded

    def _load_one(self, path: Path) -> None:
        try:
            module = _load_module(path)
            name = _register_from(module, self._ctx, str(path))
        except Exception as exc:
            logger.warning("plugin %s failed: %s", path, exc)
            return
        if name:
            self._loaded.append(name)
            logger.info("plugin loaded: %s", name)


def build_context(
    *,
    config,
    store,
    events: EventBus,
    registry,
) -> PluginContext:
    """Assemble the context handed to every plugin."""
    return PluginContext(
        config=config,
        store=store,
        events=events,
        register_executor=registry.register,
    )