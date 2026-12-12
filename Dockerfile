FROM python:3.12-slim AS openharness
ARG OPENHARNESS_REV=6007fcc371541e3d37fc617965378b532e194698
RUN python -m pip install --no-cache-dir "https://github.com/HKUDS/OpenHarness/archive/${OPENHARNESS_REV}.tar.gz"
COPY research_swarm /opt/research-swarm/research_swarm
ENV PYTHONPATH=/opt/research-swarm

FROM node:22-bookworm-slim AS claude
ARG CLAUDE_VERSION=2.1.72
RUN npm install -g "@anthropic-ai/claude-code@${CLAUDE_VERSION}"

FROM node:22-bookworm-slim AS codex
ARG CODEX_VERSION=0.172.0
RUN npm install -g "@openai/codex@${CODEX_VERSION}"
