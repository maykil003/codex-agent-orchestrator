# Contributing

Thanks for building on this. The goal of this document is that your first PR merges without
a rework cycle: it tells you what this project values, what it refuses, and how the checks
work.

## Before you write code

1. **Reproduce the bug on `main` and point at the failing line.** A fix you cannot
   reproduce has an unverified premise. If the isolation is the design (the claim query
   *refuses* to run tasks whose dependencies are unmet — by design), say so.
2. **Find the whole class.** Fixing one call site and leaving its siblings broken is a
   rejected change. Claim paths, run paths, and CLI paths share behaviour — update all of
   them.
3. **Pick the smallest sufficient footprint** (the ladder, highest rung first):
   extend existing code → CLI command → plugin/example → config key → new core surface.
   A new core module needs to be unreachable by the rungs below it.

## Project map

```
src/codex_orchestrator/
├── config.py models.py errors.py  # configuration, domain model, exception hierarchy
├── db/                            # schema migrations + the store (every read/write)
├── goals.py dependencies.py       # goal files, the dependency DAG, cascades
├── executors.py runner.py         # executor contract; the worker pool
├── resilience/                    # retry, heartbeat, recovery, health
├── codex/                         # official SDK client, app-server JSON-RPC, auth, limits
├── quota.py scheduler.py          # resource ceilings; cron schedules
├── commands.py events.py plugins.py security.py
├── dashboard/                     # HTTP + SSE server and UI
├── cli.py orchestrator.py         # CLI surface; the facade
tests/{unit,integration}/          # mirrors the layout above
docs/                              # installation, quickstart, config, CLI, architecture...
```

Read [`docs/architecture.md`](docs/architecture.md) § Invariants before changing anything
in `db/`, `runner.py`, or `resilience/` — those are the contracts.

## Rules that apply everywhere

* **Tests are behaviour contracts.** Assert outcomes (statuses, rows, HTTP payloads), never
  the shape of the source. No change-detector tests ("the count is 8" is a snapshot, not a
  contract — assert the relationship instead).
* **The offline suite is sacred.** `pytest -q -m "not network"` must stay green with no
  network and no credentials. Codex-touching tests go in `tests/integration/test_codex_live.py`
  under `@pytest.mark.network`.
* **Tests never write outside `tmp_path`.** Especially not into `~/.codex` or the repo's
  state directory.
* **No new runtime dependencies.** stdlib + `openai-codex` is the dependency surface. If
  you need a library, it belongs in an optional extra with a justified use.
* **No secrets in the repo.** Not in code, tests, examples, or docs. CI runs with no
  credentials; the Codex integration job is opt-in.
* **No defensive clutter.** No `try/except: pass` around code that cannot fail, no flags
  nobody sets, no dead code without an executable consumer.
* **Dispatch by table, not by ladders.** New executors, commands, and events go through
  the existing registries.
* **Keep it typed and small.** New functions ≤ 20 cyclomatic complexity, ≤ 300 lines,
  files ≤ 2,000 lines. Type-annotate public functions.

## Definition of done

A change is done when **all** of these hold:

- [ ] `pytest -q -m "not network"` passes — the whole suite, not just your file.
- [ ] `ruff check .` is clean.
- [ ] New behaviour ships with tests that are **red on `main` without your change**
      (prove it by stashing the change or checking out the parent commit).
- [ ] Docs updated in the same PR for any new command, config key, plugin API, or
      behaviour: `README.md` + `docs/` + `CHANGELOG.md`.
- [ ] `--json` surface covered for anything the CLI exposes.
- [ ] No change-detector tests, no source-reading tests, no `time.sleep`-based races in
      tests — poll with a deadline instead.

## Pull requests

* Branch from `main`; keep the PR to one concern; rebase before merge (a squash from a
  stale branch silently reverts newer fixes).
* Use the PR template. Paste **real** output: test counts, CLI runs. Never claim CI is
  green without looking at it.
* Commit messages: `feat(scope): what changed and why`, imperative, ≤ 72 chars. Scopes:
  `core`, `engine`, `resilience`, `codex`, `ops`, `cli`, `dashboard`, `docs`, `ci`, `test`.

## Security

* A vulnerability (credential handling, workspace escape, sandbox bypass, injection) goes
  **private**, per [`SECURITY.md`](SECURITY.md) — never a public issue or PR.
* Hardening with no consumer and no repro is still welcome as § hardening work, but say
  which boundary it crosses.

## Adding an executor

The richest contribution type. See [`docs/plugins.md`](docs/plugins.md) for the contract and
`examples/plugins/shell_executor.py` for a worked example. Ship it as:

1. the plugin (in-tree example or standalone repo),
2. a contract test mirroring `tests/unit/test_plugins.py`,
3. one integration test proving a task using it completes through the worker pool.

## Releasing (maintainers)

1. Update `CHANGELOG.md` under `## [Unreleased]` → a version heading.
2. `python -m build --sdist --wheel`; verify the wheel installs and
   `codex-orchestrator --version` runs.
3. Tag `vX.Y.Z` and push — the release workflow builds, publishes to PyPI (trusted
   publishing, no token), and attaches artifacts to the GitHub release.

## Code of conduct

Be precise, be kind, assume competence. Treat every contributor as a colleague who can
teach you something.