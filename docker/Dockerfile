# Whole-process boundary for the skill analyzer (harness spec HRN-11, tier b).
# SETUP PHASE: this file runs with network access, once, at build time. AGENT PHASE: run-isolated.sh runs the image with
# a read-only root filesystem, no capabilities, a non-root user and an egress allowlist; nothing is installed at run time.
# Pin the base image by digest before relying on it:  docker pull python:3.12-slim && docker inspect --format '{{index .RepoDigests 0}}' python:3.12-slim
ARG BASE=python:3.12-slim
FROM ${BASE}

ENV DEBIAN_FRONTEND=noninteractive PIP_NO_CACHE_DIR=1 PYTHONDONTWRITEBYTECODE=1 \
    DISABLE_TELEMETRY=1 DISABLE_AUTOUPDATER=1 CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1 \
    HOME=/tmp/home CLAUDE_CONFIG_DIR=/tmp/home/.claude

RUN apt-get update \
 && apt-get install -y --no-install-recommends nodejs npm ca-certificates \
 && rm -rf /var/lib/apt/lists/* \
 && npm install -g @anthropic-ai/claude-code@2.1.327 \
 && npm cache clean --force

# The analyzer, installed from this repository (not from an index).
COPY pyproject.toml README.md /src/
COPY skill_analyzer /src/skill_analyzer
RUN pip install /src && rm -rf /src

# A non-root user with no login shell and no home on disk (the run mounts a tmpfs at /tmp).
RUN useradd --uid 10001 --user-group --no-create-home --shell /usr/sbin/nologin analyzer
COPY docker/canary.sh /usr/local/bin/canary.sh
RUN chmod 0555 /usr/local/bin/canary.sh && mkdir -p /work /skills && chown 10001:10001 /work

USER 10001:10001
WORKDIR /work
ENTRYPOINT ["skill-analyzer"]
