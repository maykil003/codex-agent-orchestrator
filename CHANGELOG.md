# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to
Semantic Versioning.

## [Unreleased]

### Added

- **Goals and subgoals**: declarative TOML goal files with task-level and subgoal-level
  dependencies resolved by title.
- **Durable task queue**: SQLite (WAL) with ordered migrations and atomic,
  dependency-aware claiming that is safe across threads and processes.
- **Multi-agent coordination**: worker slots registered as agents, role routing
  (`worker`, `researcher`, `reviewer`), and a durable agent registry with heartbeats.
- **Parallel execution**: `run --workers N` in-process, or `codex-orchestrator worker` as
  separate processes sharing one state home.
- **Heartbeats and health**: live run stamps, stale-run interruption, and the
  `doctor`/`/api/health` probe set (database, home, codex binary + version, SDK, auth,
  backlog).
- **Automatic error recovery**: idempotent startup reconcile that interrupts dead runs,
  requeues their tasks with persisted exponential backoff, and never redones completed
  work.
- **Checkpoints and resume**: a checkpoint per attempt (including Codex thread ids) and
  thread-resume on retry.
- **Retry with exponential backoff and jitter**: durable `scheduled_for`, per-task
  attempt ceilings, permanent-error classification.
- **Quota and resource management**: claim-time concurrency, token, and task-rate
  ceilings computed from the durable record.
- **Cron schedules**: dependency-free 5-field cron with lists, ranges, steps, and
  month/day names; durable due-times; no double-firing across restarts.
- **Control commands**: `pause`, `resume`, `cancel`, `retry`, `status` — one
  implementation shared by the CLI and the dashboard.
- **Live web dashboard**: REST + SSE dashboard with the event stream, health checks, and
  the control API.
- **CLI**: `init`, `goal`, `plan`, `task`, `run`, `worker`, control commands, `status`,
  `events`, `cron`, `dashboard`, `doctor` — all with a `--json` surface.
- **Official Codex integration**: the `openai-codex` SDK client with timeout watchdog,
  cooperative cancellation, usage normalization, and an app-server JSON-RPC client for
  diagnostics; authentication is Codex's own.
- **Plugin architecture**: config paths and entry points; executors, event subscribers.
- **Security**: workspace confinement with symlink-escape rejection, and secret
  redaction across logs, events, and stored output.
- **Windows, Linux, macOS support**: tested in CI on all three.
- **Docker**: multi-stage non-root image with healthcheck, plus a compose stack.
- **Examples**: an offline end-to-end demo, two Codex-backed goal files, and a working
  `shell` executor plugin.
- **Tests**: 212 offline tests (unit + integration) and opt-in live Codex tests.
- **CI/CD**: matrix tests, lint, package smoke, Docker build, and a trusted-publishing
  release workflow.
- **Community files**: MIT license, README, full `docs/`, CONTRIBUTING, SECURITY, issue
  and PR templates.

### Security notes

- No credentials are read, written, or logged; state databases, logs, and `.env` are
  gitignored; CI runs without credentials.

## [0.1.0] — 2026-12-13

Initial release.

[Unreleased]: https://github.com/maykil003/codex-agent-orchestrator/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/maykil003/codex-agent-orchestrator/releases/tag/v0.1.0