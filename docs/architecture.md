# Architecture

## The shape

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

## Modules

| Module | Responsibility |
|---|---|
| `config.py` | TOML + env + flags → validated frozen dataclasses |
| `models.py` | Goals, subgoals, tasks, runs, agents, events, checkpoints, schedules + legal transitions |
| `db/schema.py` | Ordered migrations (the only sanctioned way to change the shape) |
| `db/store.py` | Every read/write; atomic claim+run-insert; dependency-aware queries |
| `goals.py` | Goal-file grammar, spec → rows, state rollup |
| `dependencies.py` | Terminal cascade, topological order, unmet-dependency reporting |
| `executors.py` | Executor ABC, context/outcome contracts, `codex` + `mock`, registry |
| `runner.py` | Worker pool: the attempt loop, persistence of outcomes, retry scheduling |
| `resilience/retry.py` | Exponential backoff with jitter; error classification |
| `resilience/heartbeat.py` | Live stamps; stale-run interruption |
| `resilience/recovery.py` | Idempotent startup reconcile |
| `resilience/health.py` | The real probes `doctor` and the dashboard report |
| `checkpoint.py` | Per-attempt checkpoints; resume-data assembly |
| `quota.py` | Concurrency / token / task-rate ceilings from durable data |
| `scheduler.py` | Cron schedules with durable due-times |
| `commands.py` | pause/resume/cancel/retry/status — one implementation, two surfaces |
| `events.py` | Durable event bus with subscriber isolation |
| `plugins.py` | File paths + entry points; broken plugins are reported, never fatal |
| `security.py` | Workspace confinement; secret redaction |
| `codex/` | SDK client, app-server JSON-RPC client, auth probing, retry-after extraction |
| `dashboard/` | Stdlib HTTP + SSE server, JSON API, single-page UI |
| `cli.py` | Every command, `--json` everywhere |
| `orchestrator.py` | The facade: construction order, lifecycle, one-call operations |

## Invariants

These are the properties the test suite pins (they are contracts, not implementation
details):

1. **Claiming is atomic.** A task becomes `running` and its run row appears in the same
   transaction, so no crash can leave a running task without a run. Eight concurrent
   claimers produce exactly one winner per task (`test_claim_is_atomic_across_threads`).
2. **Interrupted work is requeued, completed work is never redone.** Recovery interrupts
   stale runs, requeues their tasks with persisted backoff, and leaves succeeded tasks,
   runs, and checkpoints untouched (`tests/unit/test_recovery.py`).
3. **Dependencies gate claiming, and failure cascades.** A task is claimable only when every
   dependency has succeeded; a terminal failure or cancellation propagates to dependents
   (`tests/unit/test_dependencies.py`).
4. **Retries are durable and bounded.** Backoff is persisted (`scheduled_for`), attempts are
   capped per task, and permanent failures are not retried
   (`test_retry_with_backoff_succeeds_on_a_later_attempt`).
5. **Quotas are computed from the database**, so a restart cannot reset a window
   (`tests/unit/test_quota.py`).
6. **Control operations are idempotent and honest.** Pause never discards a running
   attempt; cancel asks it to stop; retry refuses while dependencies are unmet.
7. **Secrets do not leak.** Everything that leaves an executor passes the redactor before
   it reaches a log, an event, or the database (`test_secrets_never_reach_event_payloads`).
8. **The offline suite needs no network and no credentials.** `pytest -q -m "not network"`
   runs green on a bare checkout; only `-m network` tests touch Codex.

## Data flow of one task

```
cron tick / goal add / retry
        │
        ▼
  tasks(status=pending, deps met, not paused, scheduled_for <= now)
        │  claim_next_task()  ── atomic: task → running, attempt += 1, run row inserted
        ▼
  WorkerPool._execute: ExecutionContext (heartbeat, is_cancelled, emit, store)
        │
        ▼
  executor.execute(task, run, ctx)          # codex | mock | plugin
        │  outcome: succeeded | failed | cancelled | timeout (+ usage, checkpoint)
        ▼
  _persist: run finished, task status, checkpoint saved, events published,
            retry scheduled (backoff) or dependents cascaded, goal rolled up
```

## Concurrency model

* **In-process:** worker threads share one `Store` guarded by a lock; writes are short.
* **Cross-process:** SQLite WAL + `busy_timeout` serializes claimers, so
  `codex-orchestrator worker` x N (or across containers over a shared volume) is safe.
* **Heartbeats** flow from the worker during a turn and from the monitor's tick; a stamp
  older than `stale_run_seconds` means dead, not slow.
* **Cancellation** is cooperative: the run row carries `cancel_requested`; executors poll it
  and the SDK thread is interrupted when the SDK exposes `interrupt`.

## Failure handling, end to end

| Failure | What happens |
|---|---|
| Transient executor error | Attempt marked failed; task re-queued with backoff; retries up to `max_attempts` |
| Permanent error | Task failed; dependents cascaded; goal rolled up |
| Task timeout | Run marked `timeout`; treated as a failure (retryable) |
| Worker crash / power loss | Heartbeat goes stale; next `reconcile` interrupts the run, requeues the task |
| Operator cancel | Run flagged; executor stops; run + task marked `cancelled` |
| Restart | `reconcile` at startup, then the queue continues; schedules backfilled |
| Codex rate limit | `retry-after` hint extracted; backoff respects it |
| Missing SDK / bad config | Attempt fails non-retryably; `doctor` says exactly what to install |

## Why SQLite, and why no ORM

The workload is a single-writer queue with reads for a dashboard: SQLite in WAL mode gives
atomic claiming for free, survives crashes on every OS, and ships with Python. An ORM would
move the interesting logic (dependency-aware claims, migration ordering) into code this
project deliberately keeps explicit and tested.