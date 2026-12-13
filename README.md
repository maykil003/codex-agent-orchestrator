# codex-agent-orchestrator

**Goal-driven orchestration for [OpenAI Codex](https://github.com/openai/codex) agents.**
Break work into goals and subgoals, queue it against dependencies, run it in parallel across
agents, and survive crashes — with a persistent queue, heartbeats, checkpoints, retries,
quotas, cron scheduling, a live dashboard, and a CLI that scripts cleanly.

[![CI](https://github.com/maykil003/codex-agent-orchestrator/actions/workflows/ci.yml/badge.svg)](https://github.com/maykil003/codex-agent-orchestrator/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](pyproject.toml)
[![Docs](https://img.shields.io/badge/docs-docs%2F-brightgreen)](docs/)

---

## Why

Codex is excellent at a task. Orchestrating *many* long-running tasks — with dependencies,
rate limits, crashes, and a human who wants to pause something at 2 a.m. — is a different
problem. This project solves that one:

* **Goals and subgoals** — describe work declaratively, in TOML, with task-level dependencies.
* **A durable queue** — SQLite with WAL, atomic claiming, and a dependency-aware scheduler.
  Multiple workers, even multiple *processes*, claim without double-running anything.
* **Resilience by construction** — every attempt heartbeats; a stale run is interrupted and
  requeued with exponential backoff; every attempt checkpoints, so a resumed task continues
  its Codex thread instead of starting over.
* **Quotas that come from data** — concurrency, token, and task-rate ceilings are computed
  from the durable record, not from in-process counters, so restarts can't game them.
* **Operate it, don't babysit it** — pause/resume/cancel any subtree, inspect everything, get
  a live dashboard, schedule recurring goals with cron.

## Table of contents

- [Quickstart](#quickstart)
- [The CLI](#the-cli)
- [Goal files](#goal-files)
- [Architecture](#architecture)
- [Configuration](#configuration)
- [The dashboard](#the-dashboard)
- [Codex integration](#codex-integration)
- [Plugins](#plugins)
- [Docker](#docker)
- [Security model](#security-model)
- [Development](#development)
- [Documentation](#documentation)

## Quickstart

Requirements: Python 3.11+, and [Codex](https://github.com/openai/codex) installed and
authenticated once (`codex login`) — the orchestrator reuses that session and never stores
credentials.

```bash
pip install codex-agent-orchestrator      # the only dependency is the official openai-codex SDK

codex-orchestrator init                   # creates ./.codex-orchestrator with db + config
codex-orchestrator goal add --title "Fix the flaky test" \
    --prompt "Make tests/test_scheduler.py deterministic and report what you changed."
codex-orchestrator run                    # process the queue (Ctrl-C to stop)
codex-orchestrator status                 # what is running, ready, and blocked
codex-orchestrator dashboard              # live web UI at http://127.0.0.1:8787
```

Add the goal *before* running, or with the workers already running — the queue is durable,
so ordering does not matter:

```console
$ codex-orchestrator init
wrote: .\.codex-orchestrator\orchestrator.toml
state:  C:\...\project\.codex-orchestrator
db:     .\.codex-orchestrator\orchestrator.db

$ codex-orchestrator goal add --title "Write a haiku about persistent queues" \
    --prompt "Create haiku.txt with a haiku about persistent task queues. Reply DONE."
goal_e9719c14e0e68726  active    Write a haiku about persistent queues

$ codex-orchestrator status --events 3
tasks      agents=0  events=1  goals=1  runs=0  schedules=0  subgoals=0  tasks=1  ...
running    0
ready      1
  task_b99328cdfad0e2c3 Write a haiku about persistent queues
...
```

A runnable, offline end-to-end demo (no network, no credentials — the `mock` executor)
lives in [`examples/scripts/demo.py`](examples/scripts/demo.py):

```bash
python examples/scripts/demo.py
```

```
goal completed in 7.2s
  succeeded  Map the reporting module (attempts: 1)
      output: 12 public functions
  succeeded  Write the endpoint (attempts: 3)
      output: endpoint added; 128 tests pass
  succeeded  Run the suite (attempts: 1)
      output: 128 passed, 0 failed
runs: 5 (retries included)
agents: 3 registered: DESKTOP-w1(idle), DESKTOP-w2(idle), DESKTOP-w3(idle)
health: database=ok, home=ok, codex-binary=ok, codex-sdk=warning, codex-auth=ok, backlog=ok
```

## The CLI

Every command is a single, scriptable shot against durable state, and every command speaks
`--json`:

| Command | What it does |
|---|---|
| `init` | Create the state home (db, logs, workspaces) and a commented default config |
| `goal add file.toml` | Create a goal + subgoals + tasks from a declarative file |
| `goal add --title T --prompt P` | One-task goal; without `--prompt`, the research/implement/verify skeleton |
| `goal list\|show\|delete` | Inspect and remove goals |
| `plan --title T [--create] [--with-codex]` | Preview (or create) a task plan; Codex can write it |
| `task add\|list\|show` | Manage individual tasks (`--depends-on` for edges) |
| `run [--workers N] [--roles ...] [--once]` | Reconcile, then process the queue until Ctrl-C (or drain once) |
| `worker [--name X] [--roles ...]` | One worker slot — run several for multi-process fleets |
| `pause\|resume\|cancel <goal\|subgoal\|task> <id>` | Control any subtree; running work finishes unless you cancel it |
| `retry <task_id>` | Requeue a failed/cancelled task (attempts reset) |
| `status` | Snapshot: counts, running, ready, quota, health, recent events |
| `events\|events-tail` | The durable event log, once or live |
| `cron add\|list\|remove\|next` | Scheduled goals with a dependency-free 5-field cron |
| `dashboard [--host --port]` | Serve the live web UI |
| `doctor [--probe-app-server]` | Real diagnostics: db, codex binary + version, SDK, auth, backlog |

```bash
# drain everything that is ready, then exit (CI-friendly)
codex-orchestrator run --once --no-dashboard

# script against the JSON surface
codex-orchestrator --json status | jq '.ready[].title'

# preview a cron expression before trusting it
codex-orchestrator cron next "0 9 * * 1" --count 3

# is this installation healthy? (exit code says)
codex-orchestrator doctor
```

## Goal files

A goal file is TOML: goals contain subgoals, subgoals contain tasks, tasks point at each
other **by title** (resolved to ids on load, so order is free):

```toml
title = "Implement the usage report endpoint"
priority = 5

[[subgoals]]
title = "Research"
  [[subgoals.tasks]]
  title = "Map the reporting module"
  prompt = "List every public function in src/reporting/ with its signature."

[[subgoals]]
title = "Implement"
depends_on = ["Research"]                       # gates this whole subgoal
  [[subgoals.tasks]]
  title = "Add GET /reports/usage"
  prompt = "Add the endpoint following neighbouring conventions."
  [[subgoals.tasks]]
  title = "Test the endpoint"
  prompt = "Unit + integration tests for the new endpoint, then run the suite."
  depends_on = ["Add GET /reports/usage"]       # task-level edge

[[subgoals]]
title = "Verify"
depends_on = ["Implement"]
  [[subgoals.tasks]]
  title = "Review the diff"
  prompt = "Review the diff for correctness and security. Report; fix nothing."
  agent_role = "reviewer"                       # served by reviewer-role workers
```

Full examples: [`examples/goals/`](examples/goals/). Reference:
[`docs/configuration.md`](docs/configuration.md#goal-files).

## Architecture

```
                 ┌──────────────────────── Orchestrator (facade) ─────────────────────────┐
                 │                                                                      │
   goal files ──►│  goals.py ──► Store (SQLite, WAL) ◄── Queue scheduler (claim is atomic) │
   cron ────────►│  scheduler  ──► events (durable) ──► dashboard (HTTP + SSE)            │
                 │                                                                      │
                 │  WorkerPool ──► quota gate ──► claim_next_task() ──► executor          │
                 │                     │                             │                    │
                 │  HeartbeatMonitor ─┘        ┌─────────────────────┴─────── codex      │
                 │  RecoveryManager (reconcile  │                     └── mock / plugins  │
                 │   on start: interrupted work │                                          │
                 │   is requeued, never redone) │                                          │
                 └──────────────────────────────────────────────────────────────────────┘
```

* **The store is the contract.** Every component reads and writes SQLite; nothing depends on
  another component being alive. That is what makes multi-process workers and crash recovery
  simple: `codex-orchestrator worker` x 4 works because claiming is a single atomic
  transaction, and a task interrupted mid-run comes back through the same queue.
* **One executor interface.** `codex` (the official SDK) and `mock` (deterministic, offline)
  are built in; plugins register more. The orchestrator owns scheduling, retries, heartbeats,
  and persistence — the executor owns only execution.
* **The core stays a narrow waist.** Capability arrives through goal files, plugins, the CLI,
  and config, not through new core code paths.

Layout, module by module: [`docs/architecture.md`](docs/architecture.md).

## Configuration

`orchestrator init` writes a fully commented `orchestrator.toml`; every key has a default and
is validated at load. The essentials:

```toml
[orchestrator]
workers = 2                  # parallel slots
poll_interval_seconds = 1.0
stale_run_seconds = 120      # a silent run longer than this is interrupted and requeued

[codex]
model = ""                   # empty = your Codex default
sandbox = "workspace-write"  # read-only | workspace-write | danger-full-access
timeout_seconds = 1800

[quota]
max_concurrent_tasks = 4
max_tokens_per_hour = 0      # 0 = unlimited
retry_max_attempts = 5
retry_base_delay_seconds = 2.0   # exponential backoff with jitter

[dashboard]
host = "127.0.0.1"           # bind 0.0.0.0 only behind your own authentication
port = 8787
```

Secrets never live in this file. Codex auth is Codex's own (`codex login`, or
`OPENAI_API_KEY` in the environment); the orchestrator only *reads* the login state.
Full reference: [`docs/configuration.md`](docs/configuration.md).

## The dashboard

```bash
codex-orchestrator dashboard        # or: run (the dashboard starts with the workers)
```

`http://127.0.0.1:8787` — goals with rolled-up task state, live runs, the ready queue, the
durable event stream, health checks, and pause/resume/cancel buttons backed by the same
operations the CLI uses. The API is plain JSON over SSE:

| Endpoint | Purpose |
|---|---|
| `GET /api/status` | snapshot (counts, running, ready, quota, agents, schedules) |
| `GET /api/goals`, `/api/goals/<id>` | goals and their subgoals/tasks |
| `GET /api/tasks`, `/api/tasks/<id>` | tasks with runs and checkpoints |
| `GET /api/events?since_id=` | durable event feed |
| `GET /api/health` | the same checks `doctor` runs |
| `GET /api/stream` | SSE: status + events every second |
| `POST /api/commands` | `{"command": "pause|resume|cancel|retry", "kind", "id"}` |

## Codex integration

Task execution goes through the **official** [`openai-codex`](https://pypi.org/project/openai-codex/)
Python SDK, which drives the Codex app server (JSON-RPC over stdio). The orchestrator adds
what an unattended fleet needs:

* **Auth reuse.** ChatGPT login, device flow, or API key — all handled by Codex itself. See
  [`docs/codex-integration.md`](docs/codex-integration.md) for the exact commands.
* **Timeouts and cancellation.** Every turn runs under a watchdog and honors cooperative
  cancellation (`cancel` marks the run; the executor interrupts the thread when the SDK
  exposes it, and the result is discarded).
* **Usage normalized.** Token counts land on the run row in a canonical shape, which is what
  the quota manager consumes.
* **Diagnostics.** `doctor` checks the binary, its version, the SDK import, and the real
  login state; `doctor --probe-app-server` performs the `initialize` handshake against the
  installed app server and reports its identity.

## Plugins

Register a new executor (or anything else legitimate) without touching the core:

```python
# examples/plugins/echo.py
from codex_orchestrator.executors import TaskExecutor, TaskOutcome


class EchoExecutor(TaskExecutor):
    name = "echo"

    def execute(self, task, run, ctx):
        return TaskOutcome(status="succeeded", output=f"echo: {task.title}")


def register(ctx):
    ctx.register_executor(EchoExecutor())
```

```toml
# orchestrator.toml
[plugins]
paths = ["examples/plugins"]
```

Two more examples ship in-tree: a working `shell` executor
([`examples/plugins/shell_executor.py`](examples/plugins/shell_executor.py)) and the full
plugin API in [`docs/plugins.md`](docs/plugins.md).

## Docker

```bash
docker build -t codex-agent-orchestrator .
docker run --rm -p 8787:8787 -v orchestrator-state:/state \
    codex-agent-orchestrator dashboard

docker compose up --build     # worker + dashboard, shared state volume
```

The image runs as a non-root user, healthchecks the dashboard, and deliberately does **not**
bake in credentials — mount your host `~/.codex` (or `docker compose run worker codex login
--device-auth`) so the SDK reuses your own login. Details: `Dockerfile`,
`docker-compose.yml`.

## Security model

* **Credentials** are Codex's responsibility. The orchestrator never writes, reads, or logs
  them; `.gitignore` covers state, dbs, logs, and `.env`.
* **Workspaces are confined.** A task's workspace must live under a configured allowed root
  (or the orchestrator home's own per-task directory); symlink escapes are resolved and
  rejected. `security.allowed_workspaces` in the config is the allowlist.
* **Secrets are redacted** from logs, event payloads, and stored task output — a pattern
  list runs over everything that leaves an executor (`security.redact` in `orchestrator.toml`).
* **Sandboxing of model-generated commands is Codex's**, and it defaults to
  `workspace-write`. `danger-full-access` exists and is validated against; use it only when
  something else already contains the blast radius.
* **The dashboard binds loopback by default.** Exposing it means exposing its control API —
  put it behind your own authentication first.

Reporting: [`SECURITY.md`](SECURITY.md) — private disclosure, please.

## Development

```bash
git clone https://github.com/maykil003/codex-agent-orchestrator
cd codex-agent-orchestrator
python -m venv .venv && source .venv/bin/activate   # or .venv\Scripts\activate
pip install -e ".[dev]"

pytest -q -m "not network"    # the whole suite, offline and credential-free
pytest -q -m network          # opt-in: real Codex (needs auth on the host)
ruff check .
```

The suite is real: 212 tests (unit + integration) covering claim atomicity under 8
concurrent workers, dependency cascades, retry math, crash recovery, quotas, cron next-run
math, the dashboard over HTTP, the CLI in-process, and plugin loading — plus live,
`network`-marked probes against an installed `codex`. See
[`CONTRIBUTING.md`](CONTRIBUTING.md) for the invariants reviewers enforce.

## Documentation

| Document | Contents |
|---|---|
| [`docs/installation.md`](docs/installation.md) | Install, upgrade, verify, Docker |
| [`docs/quickstart.md`](docs/quickstart.md) | First goal, first run, first pause |
| [`docs/configuration.md`](docs/configuration.md) | Every config key, goal files, schedules |
| [`docs/cli-reference.md`](docs/cli-reference.md) | Every command, flag, and exit code |
| [`docs/architecture.md`](docs/architecture.md) | Modules, data flow, invariants |
| [`docs/codex-integration.md`](docs/codex-integration.md) | Auth modes, sandboxing, usage limits |
| [`docs/plugins.md`](docs/plugins.md) | The plugin API and executor contract |
| [`docs/python-api.md`](docs/python-api.md) | Using the orchestrator as a library |
| [`docs/troubleshooting.md`](docs/troubleshooting.md) | Doctor output, common failures |

## License

[MIT](LICENSE). The Codex SDK and CLI are OpenAI's, under their own licenses; this project
is an independent client of the public interfaces.