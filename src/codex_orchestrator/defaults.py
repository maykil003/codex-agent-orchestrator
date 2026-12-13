"""The canonical default configuration, emitted by ``codex-orchestrator init``.

This text and :mod:`codex_orchestrator.config` must stay in sync; the config
test asserts the default floor values so drift is caught.
"""

from __future__ import annotations

DEFAULT_CONFIG_TOML = """# codex-agent-orchestrator configuration
# https://github.com/maykil003/codex-agent-orchestrator/blob/main/docs/configuration.md
#
# NEVER put secrets in this file. Codex authentication is handled by Codex
# itself (ChatGPT login or OPENAI_API_KEY / CODEX_API_KEY in the environment).

[orchestrator]
# State directory (SQLite database, logs, task workspaces). Override per run
# with --home or $CODEX_ORCHESTRATOR_HOME.
# home = ".codex-orchestrator"
workers = 2                 # parallel task slots; also the default of `run --workers`
poll_interval_seconds = 1.0 # idle poll between claim attempts
heartbeat_interval_seconds = 5.0
stale_run_seconds = 120     # a silent run longer than this is considered dead
shutdown_timeout_seconds = 15
event_retention = 5000      # events kept for the dashboard

[codex]
# Integration with the official Codex SDK (openai-codex), which drives the
# Codex app server. Authentication reuses your existing `codex login` session.
binary = "codex"           # used for diagnostics (doctor)
model = ""                 # empty = your Codex default
sandbox = "workspace-write" # read-only | workspace-write | danger-full-access
executor = "codex"         # codex | mock (offline, deterministic)
timeout_seconds = 1800     # per-task timeout

[dashboard]
enabled = true
host = "127.0.0.1"         # bind to 0.0.0.0 only behind authentication
port = 8787

[security]
# Absolute directory roots tasks may write into. Empty = each task's own
# workspace directory under the orchestrator home.
allowed_workspaces = []
redact = true              # scrub secret-looking strings from logs and events
max_output_chars = 20000

[quota]
max_concurrent_tasks = 4   # hard ceiling across all workers
max_tokens_per_hour = 0    # 0 = unlimited
max_tasks_per_hour = 0     # 0 = unlimited
retry_max_attempts = 5     # per task
retry_base_delay_seconds = 2.0
retry_max_delay_seconds = 300.0
retry_jitter = 0.2

[scheduler]
enabled = true
check_interval_seconds = 30

[logging]
level = "INFO"
file = "orchestrator.log"

[plugins]
# Extra plugin files/directories to load on startup.
paths = []
"""