# Anthropic Claude Code CLI agent image.
#
# Build:  docker build -f docker/agents/claude-code.Dockerfile -t bench-clear/agents/claude-code .
# Override the CLI version with: --build-arg CLAUDE_CODE_VERSION=<semver>
# (defaults pinned for reproducibility).

FROM bench-clear/runner:latest

# Anthropic publishes Claude Code via npm. Pin to a known release so a
# nightly behaviour change in the CLI doesn't quietly invalidate stored
# run results.
ARG CLAUDE_CODE_VERSION="1.0.0"

USER root
RUN npm install -g "@anthropic-ai/claude-code@${CLAUDE_CODE_VERSION}"
USER runner

# Honor HTTPS_PROXY from the run network
ENV HTTPS_PROXY="" HTTP_PROXY=""
WORKDIR /workspace
