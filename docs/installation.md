# Installation

## Requirements

| Requirement | Version | Why |
|---|---|---|
| Python | 3.11 – 3.13 | `tomllib`, modern `sqlite3` (JSON1), `StrEnum` |
| Codex CLI | current | task execution and auth (`codex login`) |
| OS | Windows, macOS, Linux | CI tests all three |

The only runtime dependency is the official
[`openai-codex`](https://pypi.org/project/openai-codex/) SDK, which ships the matching
`codex` binary and reuses your existing Codex authentication. **No paid third-party API is
required** — you pay (or don't) through your own Codex plan or key.

## Install

```bash
pip install codex-agent-orchestrator

# verify the whole chain:
codex-orchestrator doctor
codex-orchestrator --version
```

From source:

```bash
git clone https://github.com/maykil003/codex-agent-orchestrator
cd codex-agent-orchestrator
pip install -e ".[dev]"        # dev extras add pytest and ruff
```

## Verify the installation

`doctor` is the authoritative check — it runs real probes, never cached results:

```console
$ codex-orchestrator doctor
[OK  ] database       .\.codex-orchestrator\orchestrator.db (0 tasks)
[OK  ] home           writable: .\.codex-orchestrator
[OK  ] codex-binary   C:\...\bin\codex.EXE (codex-cli 0.161.0)
[OK  ] codex-sdk      openai-codex 0.173.0
[OK  ] codex-auth     Logged in using ChatGPT
[OK  ] backlog        0 pending/ready, 0 running
```

Exit code is `0` when nothing errored, `1` otherwise — usable directly in scripts.

## Authentication (once, with Codex itself)

```bash
codex login                                # ChatGPT plan, browser flow
codex login --device-auth                  # headless / SSH
printenv OPENAI_API_KEY | codex login --with-api-key
```

The orchestrator reads the login state; it never stores or sees the credentials.
See [codex-integration.md](codex-integration.md#authentication) for the full matrix.

## Docker

```bash
docker build -t codex-agent-orchestrator .
docker run --rm codex-agent-orchestrator doctor
```

The image never contains credentials. Mount your host `~/.codex` to reuse a ChatGPT login:

```bash
docker run --rm -v "$HOME/.codex:/home/orchestrator/.codex" \
    codex-agent-orchestrator doctor
```

For a worker + dashboard deployment, use `docker compose up --build` (see
`docker-compose.yml` in the repository root).

## Upgrading

```bash
pip install -U codex-agent-orchestrator
```

State is forward-compatible: the store runs ordered migrations on first open, and
`doctor` reports the schema version. Downgrades are not supported — back up
`.codex-orchestrator/orchestrator.db` first.

## Uninstalling

```bash
pip uninstall codex-agent-orchestrator
rm -rf .codex-orchestrator        # your state home, if you no longer need it
```