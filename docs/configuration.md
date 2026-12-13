# Configuration

`codex-orchestrator init` writes a fully commented `orchestrator.toml` into your state home.
Every key has a default; unknown keys are a load error, so typos cannot silently disable
something.

Resolution order:

| Setting | Precedence |
|---|---|
| State home | `--home` flag → `$CODEX_ORCHESTRATOR_HOME` → `[orchestrator] home` → `./.codex-orchestrator` |
| Config file | `--config` → `$CODEX_ORCHESTRATOR_CONFIG` → `<home>/orchestrator.toml` |

## `[orchestrator]`

| Key | Default | Meaning |
|---|---|---|
| `workers` | `2` | Parallel task slots per `run` |
| `poll_interval_seconds` | `1.0` | Idle sleep between claim attempts |
| `heartbeat_interval_seconds` | `5.0` | How often live runs are stamped |
| `stale_run_seconds` | `120` | Silence after which a run is treated as dead |
| `shutdown_timeout_seconds` | `15` | Grace period for in-flight attempts |
| `event_retention` | `5000` | Events kept for the dashboard/log |

## `[codex]`

| Key | Default | Meaning |
|---|---|---|
| `binary` | `"codex"` | Used by `doctor` and the app-server probe |
| `model` | `""` | Empty = your Codex default |
| `sandbox` | `"workspace-write"` | `read-only` \| `workspace-write` \| `danger-full-access` |
| `executor` | `"codex"` | Default executor for new tasks |
| `timeout_seconds` | `1800` | Per-task watchdog |
| `extra_args` | `[]` | Extra argv passed to the SDK thread (version-permitting) |

Per-task overrides: `model`, `sandbox`, `executor`, and `workspace` are columns on the task —
set them in a goal file or via `task add`.

## `[dashboard]`

| Key | Default | Meaning |
|---|---|---|
| `enabled` | `true` | Start the HTTP server with `run` |
| `host` | `"127.0.0.1"` | Bind address; `0.0.0.0` exposes control endpoints |
| `port` | `8787` | HTTP port |

## `[security]`

| Key | Default | Meaning |
|---|---|---|
| `allowed_workspaces` | `[]` | Absolute roots tasks may write into; empty = per-task dirs under the home |
| `redact` | `true` | Scrub secret patterns from logs, events, stored output |
| `max_output_chars` | `20000` | Truncation for stored output |

Rules enforced by the workspace guard:

* An explicit `workspace` must be inside an allowed root, or under the home's default tree.
* `..` components are rejected outright.
* Symlinks are resolved; a link that escapes its root is rejected.
* The path must be a directory (created on demand).

## `[quota]`

| Key | Default | Meaning |
|---|---|---|
| `max_concurrent_tasks` | `4` | Hard ceiling across all workers (claim-time) |
| `max_tokens_per_hour` | `0` | Rolling token budget; `0` = unlimited |
| `max_tasks_per_hour` | `0` | Rolling succeeded-task budget |
| `retry_max_attempts` | `5` | Per task |
| `retry_base_delay_seconds` | `2.0` | First backoff delay |
| `retry_max_delay_seconds` | `300.0` | Backoff cap |
| `retry_jitter` | `0.2` | ±20% randomization so workers do not thunder together |

Backoff is `min(base * 2^(attempt-1), cap)` scaled by `1 ± jitter`, and the resulting time is
persisted on the task (`scheduled_for`) — so a delay set by one process is honored by the
next one after a restart.

## `[scheduler]`

| Key | Default | Meaning |
|---|---|---|
| `enabled` | `true` | Run the cron loop |
| `check_interval_seconds` | `30` | Tick interval |

## `[logging]`

| Key | Default | Meaning |
|---|---|---|
| `level` | `"INFO"` | `DEBUG` \| `INFO` \| `WARNING` \| `ERROR` \| `CRITICAL` |
| `file` | `"orchestrator.log"` | Relative to the home; rotating, 2 × 25 MB |

## `[plugins]`

| Key | Default | Meaning |
|---|---|---|
| `paths` | `[]` | Plugin `.py` files or directories, loaded at startup |

See [plugins.md](plugins.md).

## Goal files

TOML, parsed with the stdlib. Three sections — `title`/`description`/`priority` for the
goal, `[[subgoals]]` (optionally `depends_on` subgoal titles, which gate the whole
subgoal), and `[[tasks]]` (goal-level tasks). Task fields:

| Field | Default | Meaning |
|---|---|---|
| `title` | required | Unique within the goal |
| `prompt` | `""` | The self-contained instruction for Codex |
| `depends_on` | `[]` | **Task titles** in the same goal |
| `executor` | `"codex"` | Which executor runs it |
| `agent_role` | `"worker"` | `worker` \| `researcher` \| `reviewer` (routing) |
| `priority` | `0` | Higher claims first |
| `max_attempts` | `5` | Retry ceiling |
| `model`, `sandbox`, `workspace` | codex defaults | Per-task overrides |
| `metadata` | `{}` | Free-form; `{"mock": {...}}` drives the mock executor |

Task titles are resolved to ids on load, so a goal file is stable across re-imports and
readable in review. Cycles and missing targets are rejected at load time.

### Mock executor metadata (offline runs, CI, demos)

```toml
metadata = { mock = { delay = 0.2, fail_times = 2, fail_message = "transient",
                      fail_permanent = false, output = "all green" } }
```

* `fail_times: N` — the first N attempts fail, then it succeeds (tests retry/backoff).
* `fail_permanent: true` — the failure is not retryable (tests the cascade).
* `hang: true` — runs forever; used to prove pause/cancel/heartbeats.
* `output` — what a successful attempt reports.

## Environment variables

| Variable | Meaning |
|---|---|
| `CODEX_ORCHESTRATOR_HOME` | State directory |
| `CODEX_ORCHESTRATOR_CONFIG` | Config file path |
| `OPENAI_API_KEY` | Codex API key (consumed by Codex, never by us) |

Nothing else is read from the environment; CLI flags and the config file are the surface.