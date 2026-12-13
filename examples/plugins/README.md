# Example plugin: the `shell` executor

Sometimes a task is not a Codex turn — it's a shell command. This example plugin
shows how to add a new executor without modifying the orchestrator.

## What it does

`shell_executor.py` registers an executor named `shell`. A task with
`executor = "shell"` runs its prompt as a shell command inside the task's
workspace and reports the exit code.

## Enable it

```toml
# orchestrator.toml
[plugins]
paths = ["examples/plugins"]
```

Then:

```toml
# goal.toml
title = "Housekeeping"

[[tasks]]
title = "Disk usage"
prompt = "du -sh . | sort -h | tail -5"
executor = "shell"
```

```bash
codex-orchestrator goal add goal.toml
codex-orchestrator run --once
```

## Writing your own

A plugin module exposes either a `register(ctx)` function or a `Plugin` class
with a `register` classmethod. `ctx` gives you:

| Field | Purpose |
|---|---|
| `ctx.config` | the validated `OrchestratorConfig` |
| `ctx.store` | the SQLite store (read/write anything durable) |
| `ctx.events` | the event bus (subscribe, publish) |
| `ctx.register_executor` | register a `TaskExecutor` subclass |
| `ctx.log` | the package logger |

Rules that keep plugins safe:

- Register, don't monkey-patch. If you need new behaviour, route it through the
  registry, the event bus, or the store.
- Fail loudly at registration; the orchestrator isolates plugin *runtime*
  failures but a plugin that cannot load should say so.
- No secrets in plugin files. They live in this repository.

See `tests/unit/test_plugins.py` for the contract, and
`docs/plugins.md` for the full plugin API.