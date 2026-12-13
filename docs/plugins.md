# Plugins

Plugins extend the orchestrator without touching its source. Two discovery paths, both
explicit:

1. **Paths in config** — local `.py` files or directories:

   ```toml
   [plugins]
   paths = ["plugins", "team/executor.py"]
   ```

   Relative paths resolve against the state home; absolute paths are used as-is.
   Directories load every non-underscore `.py` file inside.

2. **Installed distributions** — advertise the entry-point group:

   ```toml
   # your-package/pyproject.toml
   [project.entry-points."codex_orchestrator.plugins"]
   my_plugin = "my_package.plugin:register"
   ```

   A callable (taking the context) or an `OrchestratorPlugin` subclass with a `register`
   classmethod are both accepted.

## The plugin context

```python
from codex_orchestrator.plugins import PluginContext  # for type hints only

def register(ctx: PluginContext) -> None:
    ...
```

| Field | Type | Use it for |
|---|---|---|
| `ctx.config` | `OrchestratorConfig` | Reading validated configuration |
| `ctx.store` | `Store` | Reading/writing durable state |
| `ctx.events` | `EventBus` | Subscribing to lifecycle events; publishing your own |
| `ctx.register_executor` | callable | Adding a `TaskExecutor` to the registry |
| `ctx.log` | `Logger` | Structured logging under the package logger |

Nothing else is handed over: there is no pool, no heartbeat monitor, no scheduler. That is
deliberate — plugins express new capability through the registry, the bus, and the store,
so the orchestrator keeps ordering and lifecycle honest.

## The executor contract

```python
from codex_orchestrator.executors import (
    CANCELLED, FAILED, SUCCEEDED, TIMEOUT,
    ExecutionContext, TaskExecutor, TaskOutcome,
)


class MyExecutor(TaskExecutor):
    name = "my-things"               # the dispatch key used by tasks
    supports_cancellation = True
    supports_checkpointing = True

    def setup(self) -> None:
        ...                          # optional: called once before any task

    def teardown(self) -> None:
        ...                          # optional: called at shutdown

    def execute(self, task, run, ctx: ExecutionContext) -> TaskOutcome:
        ctx.emit("executor.progress", {"phase": "start"})   # dashboard-friendly
        ctx.heartbeat()             # keep the run alive during long work
        if ctx.is_cancelled():
            return TaskOutcome(status=CANCELLED, error="operator cancelled")
        result = do_the_work(task.prompt)
        return TaskOutcome(
            status=SUCCEEDED,
            output=result.text,                       # redacted before storage
            usage={"input_tokens": 1, "output_tokens": 2},
            checkpoint={"external_id": result.id},    # persisted per attempt
            retryable=None,                           # False = never retry this
            artifacts={"url": result.url},
        )
```

Rules that make an executor trustworthy:

* **Return, don't raise, for task failures.** The runner wraps unexpected exceptions, but
  an executor that raises for expected failures loses its error classification.
* **Set `retryable=False` for permanent errors** (bad credentials, invalid config).
  Everything else retries under the policy.
* **Heartbeat during long work.** A silent executor is treated as dead after
  `stale_run_seconds`, however healthily it is running.
* **Poll `ctx.is_cancelled()`** and stop promptly; the runner records the cancellation.
* **Checkpoint anything that lets the next attempt continue** — for example an external
  job id. Resume data is assembled by `CheckpointManager.resume_data(task)` and is
  available to you in the same shape every attempt.

## Worked example: the shell executor

`examples/plugins/shell_executor.py` is a complete, security-annotated plugin that runs
each task's prompt as a shell command in the task workspace. Enable it and use it:

```toml
# orchestrator.toml
[plugins]
paths = ["examples/plugins"]
```

```toml
# goal.toml
title = "Housekeeping"

[[tasks]]
title = "Disk usage"
prompt = "du -sh . | sort -h | tail -5"
executor = "shell"
```

## Events worth subscribing to

| Event | When |
|---|---|
| `goal.created` | a goal is created |
| `task.started` | an attempt begins (run id, worker, executor) |
| `task.attempt_failed` | an attempt failed (retry pending) |
| `task.retry_scheduled` | a retry was scheduled (next run time) |
| `task.succeeded` / `task.failed` / `task.cancelled` | terminal outcomes |
| `checkpoint.saved` | a checkpoint was persisted |
| `schedule.fired` | a cron schedule created a goal |
| `control.paused` / `control.resumed` / `control.cancelled` | operator actions |
| `run.stale` | a run stopped heartbeating |

```python
def register(ctx):
    def on_event(event):
        if event.type == "task.failed":
            ctx.log.error("task %s failed: %s", event.entity_id, event.payload.get("error"))

    ctx.events.subscribe(on_event)
```

## Failure behaviour

A plugin that cannot load (syntax error, import failure, exception in `register`) is
logged and skipped — the orchestrator still starts, and `doctor` plus the startup log say
what failed. Broken *runtime* behaviour is isolated per executor by the runner's exception
handling and the retry policy.

## Testing your plugin

Mirror the built-in contract tests:

```python
def test_my_executor_contract(store, config):
    registry = ExecutorRegistry()
    registry.register(MyExecutor())
    task = store.create_task(goal_id=..., title="t", executor="my-things")
    claimed = store.claim_next_task(worker="t", agent_id=None, roles=["worker"])
    ctx = ExecutionContext(logger=..., emit=..., heartbeat=..., is_cancelled=lambda: False)
    outcome = registry.get("my-things").execute(task, claimed.run, ctx)
    assert outcome.status == SUCCEEDED
```

`tests/unit/test_plugins.py` shows the full pattern, including directory loading and
failure isolation.