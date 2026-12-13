# Quickstart

Ten minutes from install to a completed, verified goal.

## 1. Initialize a project state directory

```bash
cd your-project
codex-orchestrator init
```

Creates:

```
.codex-orchestrator/
├── orchestrator.toml     # commented defaults; edit freely
├── orchestrator.db       # SQLite (WAL) — the durable queue and history
├── orchestrator.log      # rotating log
└── workspaces/           # one per-task workspace, created on demand
```

Override the location any time with `--home /path` or `$CODEX_ORCHESTRATOR_HOME`.

## 2. Add your first goal

A single-task goal is the fastest path:

```bash
codex-orchestrator goal add \
  --title "Harden the parser" \
  --prompt "Make parse_config reject unknown keys with a clear error, add tests, and report the diff."
```

A multi-phase goal, using the built-in research → implement → verify skeleton:

```bash
codex-orchestrator plan --title "Add retry to the API client" --create
```

Or hand it a full plan in TOML — see [configuration.md § Goal files](configuration.md#goal-files)
and [`examples/goals/`](../examples/goals/):

```bash
codex-orchestrator goal add examples/goals/feature-implementation.toml
```

## 3. Run the queue

```bash
codex-orchestrator run
```

Workers claim tasks, run them through Codex, heartbeat, checkpoint, and record usage.
Watch it from a second terminal:

```bash
codex-orchestrator status          # one-shot
codex-orchestrator events-tail     # live durable event log
```

Stop with Ctrl-C: in-flight attempts finish or are marked interrupted; on the next start,
recovery requeues them (completed work is never discarded).

Drain-once mode for CI:

```bash
codex-orchestrator run --once --no-dashboard --timeout 900
```

## 4. Pause, cancel, retry

```bash
codex-orchestrator pause goal goal_ab12...     # no new tasks start; running work finishes
codex-orchestrator resume goal goal_ab12...
codex-orchestrator cancel task task_cd34...    # asks a running attempt to stop
codex-orchestrator retry task task_cd34...     # requeue with attempts reset
```

A paused *goal* keeps its running task alive so you do not throw away a long turn's work;
cancelling is the operation that stops one.

## 5. The dashboard

```bash
codex-orchestrator dashboard
# open http://127.0.0.1:8787
```

Goals with rolled-up state, live runs, the ready queue, the event stream, health checks —
and the same pause/resume/cancel buttons the CLI exposes. It starts automatically with
`run` unless `dashboard.enabled = false`.

## 6. Schedule recurring work

```bash
codex-orchestrator cron add weekly-maintenance "0 9 * * 1" "Audit dependencies and report drift"
codex-orchestrator cron next "0 9 * * 1" --count 3     # sanity-check the times
codex-orchestrator cron list
```

Schedules are durable: a missed window fires once on the next tick and then advances —
never twice, never lost.

## 7. Try it without Codex (offline)

The `mock` executor runs the identical machinery — claiming, dependencies, retries with
backoff, checkpoints, quotas, dashboards — with no network and no credentials:

```bash
python examples/scripts/demo.py
```

Use it for CI, demos, and development of the orchestrator itself.

## Next steps

* [cli-reference.md](cli-reference.md) — every command and flag
* [configuration.md](configuration.md) — config keys and goal-file grammar
* [architecture.md](architecture.md) — how the pieces fit
* [plugins.md](plugins.md) — write your own executor