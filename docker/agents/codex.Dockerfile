# OpenAI Codex CLI agent image.
#
# Build:  docker build -f docker/agents/codex.Dockerfile -t bench-clear/agents/codex .
# Override the CLI version with: --build-arg CODEX_VERSION=<semver>.

FROM bench-clear/runner:latest

# Pin codex CLI release. Headless invocation semantics have changed
# between minors; freeze the version we tested against.
ARG CODEX_VERSION="0.20.0"

USER root
RUN npm install -g "@openai/codex@${CODEX_VERSION}"
USER runner

WORKDIR /workspace
