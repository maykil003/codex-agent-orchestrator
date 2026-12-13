# Python API

The CLI is a thin shell over this API; everything it does, you can do in-process.

## The facade

```python
from codex_orchestrator import Orchestrator

with Orchestrator() as orch:            # opens the store, builds the subsystems
    goal = orch.add_goal_file("goal.toml")
    orch.start(workers=3)               # reconcile + heartbeat + scheduler + pool + dashboard
    ...
    orch.stop()
```

`Orchestrator()` with no arguments resolves configuration exactly like the CLI
(`--home` equivalent: `Orchestrator(config)` or `open_orchestrator(path, home=...)`).

### Constructor

```python
Orchestrator(config: OrchestratorConfig | None = None, *, config_path=None, home=None)
```

Construction order (and the reason for it): config → store → event bus → security/quota/
retry/checkpoints → executors (+ plugins at `start`) → resilience → pool → dashboard.
`connect()` is idempotent; `close()` stops threads and closes the store.

### Configuration in code

```python
from codex_orchestrator.config import load_config

config = load_config(                      # TOML file + env, validated
    overrides={"home": "/tmp/state", "workers": 4},
)
```

### Lifecycle

| Method | Effect |
|---|---|
| `load_plugins()` | Load configured plugins; returns their names |
| `start(workers=None, dashboard=None, roles=("worker",))` | Reconcile, then start everything |
| `run_forever(...)` | `start()` then block until Ctrl-C |
| `stop()` | Stop pool, heartbeat, scheduler, dashboard |
| `close()` | `stop()` + close the store |

### Goals and schedules

```python
from codex_orchestrator.goals import GoalSpec, SubgoalSpec, TaskSpec, create_goal_from_spec

spec = GoalSpec(
    title="Migrate the schema",
    subgoals=(
        SubgoalSpec(
            title="Prepare",
            tasks=(TaskSpec(title="Backup", prompt="Snapshot the database."),),
        ),
    ),
)
goal = create_goal_from_spec(orch.store, spec)

schedule = orch.create_schedule(
    name="weekly", cron="0 9 * * 1", prompt="Audit dependencies and report drift",
    template={"title": "Weekly audit", "priority": 1},   # optional goal template
)
```

### Control

```python
orch.pause("goal", goal.id)     # blocks new work; running attempts continue
orch.resume("goal", goal.id)
orch.cancel("task", task.id)    # pending → cancelled; running asked to stop
orch.retry(task.id)             # requeue with attempts reset
snapshot = orch.status()        # counts, running, ready, quota, events, fleet
recovery = orch.reconcile()     # run recovery on demand
report = orch.health()          # list[CheckOutcome]
auth = orch.auth_status()       # probe_auth()
probe = orch.app_server_probe() # app-server handshake
```

### The store

Most integrations read through `orch.store` instead of re-implementing queries:

```python
tasks = orch.store.list_tasks(goal_id=goal.id)
ready = orch.store.ready_tasks(limit=10, roles=["researcher"])
runs = orch.store.list_runs(task_id=task.id)
latest = orch.checkpoints.latest(task.id, kind="codex-thread")
events = orch.store.list_events(since_id=0, limit=100)
```

`Store` is a plain class over `sqlite3` with a lock; it is safe to share across threads in
one process, and across processes via SQLite's own locking.

### Executors

```python
from codex_orchestrator.executors import ExecutionContext, TaskOutcome

class MyExecutor:  # implements the TaskExecutor protocol
    name = "mine"
    def execute(self, task, run, ctx: ExecutionContext) -> TaskOutcome: ...

orch.executors.register(MyExecutor())
```

See [plugins.md](plugins.md) for the full contract and the tested example plugin.

### Events

```python
def on_failure(event):        # event: dataclass Event(type, entity, entity_id, level, payload, ts, id)
    print(event.type, event.payload)

orch.events.subscribe(on_failure)
orch.events.unsubscribe(on_failure)
```

### The dashboard in your own process

```python
from codex_orchestrator.dashboard import serve

server = serve(orch, host="127.0.0.1", port=9000)
print(server.url)
server.shutdown()
```

## Threading and process notes

* Worker threads, the heartbeat monitor, the scheduler, and the dashboard are daemon
  threads started by `start()`.
* For multi-process fleets, run `codex-orchestrator worker` per process against the same
  state home; claiming is atomic in the database, so the fleet is safe by construction.
* Everything is async-safe as long as you do not mutate shared models concurrently; the
  store serializes writes.