# AGENTS.md — repo guide for agents working here

This file is the entry point for any automated contributor (Codex, Claude, or a human
following the same rules). Read it before changing code, tests, or docs.

## What this project is

A goal-driven orchestrator for OpenAI Codex agents: goals/subgoals, a durable SQLite queue,
parallel workers, heartbeats, checkpoints, retries, quotas, cron schedules, a live
dashboard, and a CLI. See `README.md` for the user-facing story and
`docs/architecture.md` for the internals.

## Layout

```
src/codex_orchestrator/
├── config.py models.py errors.py  # configuration, domain model, exception hierarchy
├── db/schema.py db/store.py       # ordered migrations; every read and write
├── goals.py dependencies.py       # goal files, the dependency DAG, terminal cascades
├── executors.py runner.py         # executor contract; the worker pool
├── resilience/                    # retry, heartbeat, recovery, health
├── codex/                         # official SDK client, app-server JSON-RPC, auth, limits
├── quota.py scheduler.py          # resource ceilings; cron schedules
├── commands.py events.py plugins.py security.py
├── dashboard/                     # HTTP + SSE server, JSON API, single-page UI
├── cli.py orchestrator.py         # CLI surface; the facade
tests/unit tests/integration/      # mirrors the layout above
docs/                              # installation, quickstart, configuration, CLI, ...
```

## House rules

* **The store is the contract.** Claiming is one atomic transaction; never add a second
  write path for the same state change. If you need new durable state, add a migration.
* **Behaviour contracts, not snapshots.** Tests assert relationships and outcomes, never
  the shape of the source. No change-detector tests.
* **The offline suite stays offline.** `pytest -q -m "not network"` must pass with no
  network and no credentials. Codex-touching tests are `@pytest.mark.network` and live in
  `tests/integration/test_codex_live.py`.
* **Tests never write outside `tmp_path`.** Especially not into `~/.codex`.
* **No new runtime dependencies.** stdlib + `openai-codex`. New libraries need an optional
  extra and a justification in the PR.
* **Dispatch by table.** Executors, commands, and events go through their registries.
* **Public API is typed.** New functions: ≤ 20 cyclomatic complexity, ≤ 300 lines,
  nesting ≤ 6. Files ≤ 2,000 lines.
* **Docs travel with the change.** A new command, config key, plugin API, or behaviour
  updates `README.md` + `docs/` + `CHANGELOG.md` in the same PR.
* **No secrets in the repo.** State, databases, logs, and `.env` are gitignored; CI runs
  without credentials.

## Before you say a change is done

```bash
pytest -q -m "not network"   # the whole suite, not just your file
ruff check .                 # clean
python examples/scripts/demo.py   # offline end-to-end lifecycle still completes
```

New behaviour ships with tests that are red without it. Prove it by checking out the
parent commit if you cannot stash.

## Security invariants

* Credentials belong to Codex, not to this project. Never read, write, or log them.
* Workspaces stay inside the allowed roots; symlink escapes are rejected.
* Everything an executor returns is redacted before it reaches a log, an event, or the
  database.
* The dashboard binds loopback by default; changing that means exposing the control API.

## When in doubt

Prefer the smallest sufficient change, and prefer extending existing code over adding
surface. If a task is genuinely ambiguous, ask instead of guessing — an honest question
is cheaper than a wrong merge.