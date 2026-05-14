# OpenCode CLI agent image.
#
# Build:  docker build -f docker/agents/opencode.Dockerfile -t bench-clear/agents/opencode .
# Override the CLI version with: --build-arg OPENCODE_VERSION=<semver>.

FROM bench-clear/runner:latest

# Pin opencode CLI release.
ARG OPENCODE_VERSION="0.5.0"

USER root
RUN npm install -g "opencode@${OPENCODE_VERSION}"
USER runner

WORKDIR /workspace
