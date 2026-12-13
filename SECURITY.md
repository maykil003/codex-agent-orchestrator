Security Policy

## Supported versions

Security fixes land on the latest released version and are backported to the previous
minor when the change is low-risk and the version is less than 12 months old.

| Version | Supported |
|---|---|
| Latest release | ✅ |
| Older releases | ⚠️ best effort, see above |

## Reporting a vulnerability

**Please do not open a public issue, PR, or discussion for a security bug.** Report it
privately:

* GitHub Security Advisories: `https://github.com/maykil003/codex-agent-orchestrator/security/advisories/new`
* Email: `security@nousresearch.com` with the repository name in the subject

Include: a description, the affected version, a reproduction on `main` (steps or a PR
branch), and the impact you believe it has. We acknowledge within 72 hours and aim to ship
a fix or mitigation within 14 days, with credit unless you ask otherwise.

## Scope

In scope — anything where this project's trust boundary can be crossed:

* Credential handling: reading, logging, storing, or leaking Codex auth (tokens, cookies,
  API keys) anywhere — logs, events, database, dashboard, crash dumps.
* Workspace confinement: escapes from `security.allowed_workspaces` (symlinks, `..`,
  TOCTOU between check and use), including the default per-task workspace.
* Sandbox bypass: running model-generated commands outside the configured Codex sandbox,
  or silently upgrading `read-only`/`workspace-write` to `danger-full-access`.
* Injection: shell/command injection through task prompts, goal files, config values, or
  plugin paths; path injection into the state home.
* The dashboard: auth/CSRF weaknesses in the control API (`POST /api/commands`), SSE
  injection, or binding beyond loopback without saying so loudly.
* The dependency chain: a supply-chain problem in the runtime dependency set.
* Data integrity: a path by which completed runs or checkpoints could be lost or forged,
  or queue claiming could double-run a task.

Out of scope (report as normal issues):

* Codex CLI/SDK vulnerabilities themselves — report those to OpenAI; we are a client of
  their public interfaces.
* Anything requiring the operator to already have full control of the host or Codex
  account.
* Issues in example or demo plugins when they are used exactly as documented with the
  documented warnings (the `shell` example is explicitly "only for workspaces you trust").

## Security model (what we guarantee)

1. **Credentials never belong to this project.** Authentication is Codex's own
   (`codex login`, `OPENAI_API_KEY` in the environment). The orchestrator reads the login
   state for diagnostics and stores nothing. `doctor` reports which mode is active.
2. **Workspace confinement is enforced, not advised.** Every task workspace is resolved
   and checked before an executor runs; symlink escapes and parent traversals are rejected;
   allowed roots are absolute paths you configure.
3. **Secrets are redacted on the way out.** Everything an executor returns passes a
   pattern-based redactor before it reaches a log line, an event payload, or the database.
   The redactor is defence in depth — not a substitute for keeping secrets out of prompts.
4. **Sandboxing of model-generated commands is Codex's**, configured by you, validated at
   load. The default is `workspace-write`.
5. **The dashboard binds loopback by default** and its control surface is documented as
   network-exposing when you change that.
6. **Secrets in the repository are prevented by structure:** state, databases, logs, and
   `.env` are gitignored; CI runs without credentials; the Codex integration job is
   opt-in via a repository variable.

## Hardening work

If you find something that is not exploitable today but weakens one of the boundaries
above (for example a redaction pattern that misses a token format), that is welcome public
work — open an issue with the boundary crossed and a repro, and follow the normal PR flow.