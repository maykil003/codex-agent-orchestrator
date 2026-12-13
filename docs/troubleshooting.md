# Troubleshooting

Start here: `codex-orchestrator doctor` runs every real probe and prints what is broken,
with exit code 1 on any error. Then read the log at
`<home>/orchestrator.log` (or `-v` for stderr).

## codex-sdk: "openai-codex not installed"

```
[WARN] codex-sdk  openai-codex not installed; install with: pip install openai-codex
```

The SDK is the one runtime dependency. Install it:

```bash
pip install openai-codex          # or: pip install -U codex-agent-orchestrator
```

Tasks will fail *non-retryably* with this message until the SDK is present — that is
intentional (a retry cannot fix a missing package).

## codex-auth: "not logged in"

Authenticate once with Codex itself:

```bash
codex login                                # browser / ChatGPT plan
codex login --device-auth                  # headless
printenv OPENAI_API_KEY | codex login --with-api-key
```

The orchestrator never stores credentials; it reads the login state.

## codex-binary: not found on PATH

`doctor` cannot find `codex`. Either install the Codex CLI (it also comes with the SDK
package `openai-codex-cli-bin`) or point the config at it:

```toml
[codex]
binary = "C:/path/to/codex.exe"
```

## Tasks stay `pending` forever

Checklist, in order:

1. **Dependencies** — a task is claimable only when every dependency has *succeeded*.
   `codex-orchestrator task show <id>` lists `depends_on`.
2. **Paused** — the goal or the task is paused. `status` shows `paused`.
3. **Scheduled** — a retry scheduled a future `scheduled_for`. It becomes claimable then.
4. **Role routing** — the task's `agent_role` is not served by any worker.
   `run --roles worker researcher reviewer`, or set the task's role to `worker`.
5. **Quota** — `status` prints the quota window; a full ceiling blocks claims.
6. **Goal cancelled** — a cancelled goal never dispatches new tasks.

## Everything fails immediately with the same error

Look at `codex-orchestrator events` (or the task's runs): a permanent error is marked
`retryable=False` by the executor and will not be retried. Fix the cause, then
`codex-orchestrator retry <task_id>` to requeue with attempts reset.

## A run was interrupted

Expected after a crash, power loss, or `kill`. On the next start, recovery:

* interrupts the stale run (`run.interrupted` event),
* requeues the task with backoff (`scheduled_for`),
* keeps completed runs and checkpoints.

If you *want* to force it sooner: `codex-orchestrator retry <task_id>`.

## The dashboard does not start

* `[dashboard] enabled = false` — enable it or run `codex-orchestrator dashboard`.
* Port in use — `dashboard --port 9000`; the log prints the actual bind.
* On a remote host: `host = "0.0.0.0"` exposes the **control API** to the network. Put it
  behind your own authentication (reverse proxy) first.

## "database is locked"

Rare with WAL. It means a long transaction or an external tool holding the db. Stop the
orchestrator, retry, and check for stray processes with the home open
(`codex-orchestrator status` still works read-only). Backups: stop first, then copy
`orchestrator.db`.

## Windows specifics

* Paths: the state home accepts any native path; `--home` and the config use the same
  resolution on all OSes.
* Long paths: keep the home under a short root if your tools dislike >260 characters.
* Antivirus: exclude the home directory if `orchestrator.db-wal` churn trips heuristics.

## macOS specifics

* Python from python.org is fine; ensure `sqlite3` is recent (3.35+ for
  `UPDATE ... RETURNING`): `python -c "import sqlite3; print(sqlite3.sqlite_version)"`.
* Gatekeeper: if `codex` cannot run, `xattr -d com.apple.quarantine $(which codex)` once.

## Getting help

Gather these and open an issue:

```bash
codex-orchestrator --version
codex --version
codex-orchestrator doctor
python -c "import sqlite3; print(sqlite3.sqlite_version)"
```

plus the relevant `<home>/orchestrator.log` excerpt — **redact secrets** before pasting.
The issue templates ask for exactly this.