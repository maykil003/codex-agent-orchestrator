# CLI reference

Binary: `codex-orchestrator`. Global flags come before the command:

```
codex-orchestrator [--home DIR] [--config FILE] [--json] [-v] <command> ...
```

| Global flag | Meaning |
|---|---|
| `--home DIR` | State directory for this invocation |
| `--config FILE` | Config file for this invocation |
| `--json` | Machine-readable output (works everywhere) |
| `-v, --verbose` | Debug logging |
| `--version` | Print the version and exit |

Exit codes: `0` success, `1` unhealthy (`doctor`), `2` usage/domain error, `3` a Codex plan
could not be parsed, `130` interrupted.

## `init`

```bash
codex-orchestrator init [--force] [--path DIR]
```

Creates the state home, writes the commented default config (never clobbers without
`--force`), prepares the database.

## `goal`

```bash
codex-orchestrator goal add [FILE] [--title T] [--prompt P] [--description D]
                            [--priority N] [--plan] [--with-codex]
codex-orchestrator goal list [--status active|completed|failed|cancelled]
codex-orchestrator goal show GOAL_ID
codex-orchestrator goal delete GOAL_ID
```

* `goal add FILE` — create from a TOML goal file.
* `goal add --title T --prompt P` — a one-task goal.
* `goal add --title T` (no prompt) — the research/implement/verify skeleton.
* `--with-codex` — ask Codex to expand the goal; the answer is parsed defensively and
  shown before anything is created.
* `goal delete` — cascade: tasks, runs, and checkpoints go with it.

## `plan`

```bash
codex-orchestrator plan --title T [--description D] [--create] [--with-codex]
```

Prints a task plan. `--create` writes it to the store. Without `--with-codex` the plan is
the offline skeleton (no network, no credentials).

## `task`

```bash
codex-orchestrator task add GOAL_ID --title T --prompt P [--depends-on ID ...]
                           [--executor NAME] [--role ROLE] [--priority N]
codex-orchestrator task list [--goal ID] [--status pending|ready|running|succeeded|failed|cancelled]
codex-orchestrator task show TASK_ID
```

`--depends-on` takes task **ids** here (files accept titles).

## `run`

```bash
codex-orchestrator run [--workers N] [--roles R ...] [--once] [--timeout SEC] [--no-dashboard]
```

Reconciles durable state (interrupted work requeued, agents re-registered), then starts the
heartbeat monitor, the cron scheduler, the worker pool, and the dashboard. Ctrl-C stops
gracefully; a second Ctrl-C exits now, leaving interrupted runs to recovery.

* `--roles` — which task roles these workers serve (default `worker`). Serve mixed fleets
  with `--roles worker researcher reviewer`.
* `--once --no-dashboard --timeout 900` — drain the ready queue and exit (CI).

## `worker`

```bash
codex-orchestrator worker [--name NAME] [--roles R ...]
```

One worker slot as its own process, for multi-process deployments (containers, systemd
units). The store serializes claiming across processes.

## `pause` / `resume` / `cancel`

```bash
codex-orchestrator pause   <goal|subgoal|task> ID [--kind] ...
codex-orchestrator resume  <goal|subgoal|task> ID
codex-orchestrator cancel  <goal|subgoal|task> ID [--keep-running]
```

* **pause** blocks new claims; running attempts continue (their work is not thrown away).
* **resume** clears the flags.
* **cancel** moves pending work to `cancelled` and asks running attempts to stop;
  `--keep-running` leaves live attempts alone.

Cascades: cancelling a goal cancels its pending tasks and the subgoals.

## `retry`

```bash
codex-orchestrator retry TASK_ID
```

Requeues a failed or cancelled task: status → `pending`, attempts → 0, error cleared.
Refuses (with the reason) while the task runs or its dependencies are unmet.

## `status`

```bash
codex-orchestrator status [--events N]
```

One snapshot: per-table counts, running runs, the ready queue, agent fleet, quota window,
recent events, and the health checks.

## `events` / `events-tail`

```bash
codex-orchestrator events            # print the log once
codex-orchestrator events-tail [--interval 1.0]
```

The durable event log — every claim, attempt, failure, retry, control change.

## `cron`

```bash
codex-orchestrator cron add NAME "0 9 * * 1" PROMPT [--template FILE]
codex-orchestrator cron list
codex-orchestrator cron remove NAME
codex-orchestrator cron next "0 9 * * 1" [--count 5]
```

Standard 5-field cron (`minute hour day-of-month month day-of-week`), including lists,
ranges, steps, and month/day names (`JAN`, `MON`). `next` never touches the store — it just
computes, so you can verify an expression before trusting it.

## `dashboard`

```bash
codex-orchestrator dashboard [--host H] [--port P]
```

Serves the UI and API in the foreground. With `run`, the dashboard starts in the background
unless disabled.

## `doctor`

```bash
codex-orchestrator doctor [--probe-app-server]
```

Real probes, in order: database (opens it and counts), state home writability, `codex`
binary + version, the `openai-codex` SDK import, the Codex login state, backlog and stale
runs. With `--probe-app-server`, performs the JSON-RPC `initialize` handshake against the
installed app server and reports its identity (user agent, `$CODEX_HOME`, platform).