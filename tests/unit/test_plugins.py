"""Plugin manager: file loading, executor registration, failure isolation."""

from __future__ import annotations

import textwrap

import pytest

from codex_orchestrator.errors import ConfigError
from codex_orchestrator.events import EventBus
from codex_orchestrator.executors import SUCCEEDED, ExecutionContext, ExecutorRegistry

PLUGIN_SOURCE = textwrap.dedent(
    '''
    """Example plugin: echoes the task title as its output."""
    from codex_orchestrator.executors import TaskExecutor, TaskOutcome


    class EchoExecutor(TaskExecutor):
        name = "echo"
        supports_cancellation = True

        def execute(self, task, run, ctx):
            return TaskOutcome(status="succeeded", output=f"echo: {task.title}")


    def register(ctx):
        ctx.register_executor(EchoExecutor())
    '''
)

BROKEN_SOURCE = "def register(ctx):\n    raise RuntimeError('bad plugin')\n"


def _manager(tmp_path, store, config, registry):
    from codex_orchestrator.plugins import build_context

    manager_ctx = build_context(config=config, store=store, events=EventBus(store), registry=registry)
    from codex_orchestrator.plugins import PluginManager

    return PluginManager(manager_ctx)


def test_plugin_file_registers_an_executor(tmp_path, store, config) -> None:
    registry = ExecutorRegistry()
    plugin = tmp_path / "echo_plugin.py"
    plugin.write_text(PLUGIN_SOURCE, encoding="utf-8")
    manager = _manager(tmp_path, store, config, registry)
    loaded = manager.load_paths([str(plugin)])
    assert "echo" in registry.names()
    assert loaded  # some plugin name was reported


def test_plugin_directory_loads_every_module(tmp_path, store, config) -> None:
    registry = ExecutorRegistry()
    folder = tmp_path / "plugins"
    folder.mkdir()
    (folder / "one.py").write_text(PLUGIN_SOURCE, encoding="utf-8")
    (folder / "_ignored.py").write_text("raise RuntimeError('must not load')", encoding="utf-8")
    manager = _manager(tmp_path, store, config, registry)
    manager.load_paths([str(folder)])
    assert "echo" in registry.names()


def test_broken_plugin_is_reported_not_fatal(tmp_path, store, config) -> None:
    registry = ExecutorRegistry()
    plugin = tmp_path / "broken.py"
    plugin.write_text(BROKEN_SOURCE, encoding="utf-8")
    manager = _manager(tmp_path, store, config, registry)
    manager.load_paths([str(plugin)])  # must not raise
    assert registry.names() == []


def test_missing_plugin_path_raises(tmp_path, store, config) -> None:
    manager = _manager(tmp_path, store, config, ExecutorRegistry())
    with pytest.raises(ConfigError, match="plugin path not found"):
        manager.load_paths([str(tmp_path / "nope.py")])


def test_plugin_executor_runs_real_work(tmp_path, store, config) -> None:
    registry = ExecutorRegistry()
    plugin = tmp_path / "echo_plugin.py"
    plugin.write_text(PLUGIN_SOURCE, encoding="utf-8")
    manager = _manager(tmp_path, store, config, registry)
    manager.load_paths([str(plugin)])
    goal = store.create_goal(title="G")
    task = store.create_task(goal_id=goal.id, title="hello", executor="echo")
    claimed = store.claim_next_task(worker="w", agent_id=None, roles=["worker"])
    assert claimed is not None
    executor = registry.get("echo")
    ctx = ExecutionContext(
        logger=__import__("logging").getLogger("t"),
        emit=lambda *a, **k: None,
        heartbeat=lambda: None,
        is_cancelled=lambda: False,
    )
    outcome = executor.execute(task, claimed.run, ctx)
    assert outcome.status == SUCCEEDED
    assert outcome.output == "echo: hello"