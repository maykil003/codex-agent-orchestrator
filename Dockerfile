# syntax=docker/dockerfile:1
# Multi-stage build for codex-agent-orchestrator.
#
# Build:  docker build -t codex-agent-orchestrator .
# Run:    docker run --rm -p 8787:8787 -v orchestrator-state:/state codex-agent-orchestrator dashboard
FROM python:3.12-slim AS builder

ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# uv produces reproducible, fast installs and respects upper bounds.
COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

WORKDIR /build
COPY pyproject.toml README.md ./
COPY src ./src
RUN uv pip install --system --no-deps . && \
    uv pip install --system "openai-codex>=0.150"

FROM python:3.12-slim AS runtime

# Codex needs git and ca-certificates; curl is for HEALTHCHECK.
RUN apt-get update && \
    apt-get install -y --no-install-recommends git ca-certificates curl && \
    rm -rf /var/lib/apt/lists/*

COPY --from=builder /usr/local/lib/python3.12/site-packages /usr/local/lib/python3.12/site-packages
COPY --from=builder /usr/local/bin /usr/local/bin

# Never run as root: the orchestrator writes its state here.
RUN useradd --create-home --uid 10001 orchestrator
ENV CODEX_ORCHESTRATOR_HOME=/state
WORKDIR /state
USER orchestrator

VOLUME ["/state"]
EXPOSE 8787

HEALTHCHECK --interval=30s --timeout=10s --start-period=10s --retries=3 \
    CMD curl -fsS http://127.0.0.1:8787/api/health || exit 1

ENTRYPOINT ["codex-orchestrator"]
CMD ["--help"]