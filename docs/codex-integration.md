# Codex integration

The orchestrator is a client of Codex's public interfaces: the official
`openai-codex` Python SDK (which drives the Codex app server) for task execution, the
`codex` CLI for diagnostics, and `codex login` for authentication. It invents none of
these.

## Authentication

All authentication is Codex's own. The orchestrator only *reads* the state via
`codex login status`, and reports it in `doctor`.

| Mode | Command | Notes |
|---|---|---|
| ChatGPT plan | `codex login` | Browser flow on the host; the default and recommended path |
| Headless / SSH | `codex login --device-auth` | Device-code flow, no browser needed |
| API key | `printenv OPENAI_API_KEY \| codex login --with-api-key` | The key is piped in and never stored by the orchestrator |
| Access token | `printenv CODEX_ACCESS_TOKEN \| codex login --with-access-token` | For token-rotation setups |
| Check state | `codex login status` | What `doctor`'s auth probe runs |

Docker: the image contains no credentials. Mount the host login
(`-v "$HOME/.codex:/home/orchestrator/.codex"`) or run
`docker compose run --rm worker codex login --device-auth` once.

```bash
# Full environment verification, including the app-server handshake:
codex-orchestrator doctor --probe-app-server
```

```
[OK  ] codex-binary   C:\...\bin\codex.EXE (codex-cli 0.161.0)
[OK  ] codex-sdk      openai-codex 0.173.0
[OK  ] codex-auth     Logged in using ChatGPT
[ OK ] app-server     codex-cli/0.173.0 (codex home C:\Users\me\.codex, platform windows)
```

## How a task runs

`CodexExecutor` builds a `CodexRunRequest` (prompt, workspace, model, sandbox, timeout,
optional resume thread id) and hands it to `CodexClient`, which:

1. enters the SDK's `Codex()` context (its own app-server session),
2. starts a thread — or **resumes** the one stored in the task's latest checkpoint,
3. runs the turn under a timeout watchdog, with cooperative cancellation,
4. normalizes the result: final response, items, usage → run row + checkpoint.

SDK signatures move between releases, so calls are filtered against the live signature
(`_call_supported`) and any dropped options are logged at debug level — an unknown kwarg
can never crash a turn, and silence is impossible.

## Workspaces and sandboxing

Every `codex` task gets a workspace under the state home
(`.codex-orchestrator/workspaces/<task_id>/`) or an explicit `workspace` inside your
configured `security.allowed_workspaces` roots. The `WorkspaceGuard` rejects escapes
(`..`, symlinks leaving a root) before Codex ever starts.

Codex's own sandbox then constrains what the model-generated commands may do:

| `sandbox` | Use when |
|---|---|
| `read-only` | Research, review, planning — the agent may not write |
| `workspace-write` | Implementation work (default) |
| `danger-full-access` | Only inside an externally sandboxed environment |

Per-task overrides: `sandbox` (and `model`) are task columns, settable in goal files.

## Usage limits

Codex enforces its own rate limits; the orchestrator cooperates rather than fights:

* **Our quotas** (`[quota]` in the config) are computed from the durable run record:
  concurrency, tokens/hour, tasks/hour. They apply at claim time, before any tokens are
  spent.
* **Codex's limits** surface as errors; `codex/limits.py` extracts retry-after hints from
  exception text, headers, or JSON bodies, and the retry policy honors them.
* **Our backoff** is exponential with jitter (`base * 2^(attempt-1)`, capped, ±jitter%) so
  a fleet recovering together does not stampede.

## The app server directly

`codex app-server` speaks JSON-RPC 2.0 over stdio (no `jsonrpc` header on the wire).
`codex/app_server.py` implements a minimal client used for diagnostics and as the hook
point for future approval handling. It is exercised against the real binary in the
`network`-marked test suite:

```bash
pytest -q -m network -k app_server
```

Protocol summary (from the official docs):

* Handshake: `initialize` with `clientInfo` (name, version) and optional
  `capabilities.experimentalApi`, then the `initialized` notification.
* The `initialize` response carries `codexHome`, `platformOs`, `platformFamily`, and
  `userAgent` — exactly what `doctor --probe-app-server` prints.
* Invalid ids or more than 100 entries in an array return `-32602`.

## Offline development

The `mock` executor implements the same `TaskExecutor` contract with deterministic,
metadata-driven behavior (delay, fail N times, hang, output). The entire orchestrator —
queue, dependencies, retries, heartbeats, recovery, quotas, dashboard — is tested and
demoed against it, no network required:

```bash
python examples/scripts/demo.py
```

## What we deliberately do not do

* No credential storage, cookie jars, or token scraping.
* No parallel quota system: ours is derived from Codex's usage plus configurable policy.
* No private mirrors of the SDK: `openai-codex` is the dependency, version-bounded.