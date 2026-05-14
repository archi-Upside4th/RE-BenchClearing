# Agent + grader base image.
# Build with: docker build -f docker/runner.Dockerfile -t bench-clear/runner
# Override foundry version with: --build-arg FOUNDRY_VERSION=<tag-or-sha>
# (e.g. --build-arg FOUNDRY_VERSION=v1.7.1, or a 40-char commit SHA).
#
# Reproducibility note. Every version pinned here is intentional — bench-clear
# results need to be reproducible across machines and weeks. If you bump
# anything, bump it explicitly with a build-arg, don't replace the default
# silently.

# Pin to a python 3.12 minor.  `python:3.12-slim` is a moving target; pinning
# to a specific patch tag freezes the OS + interpreter combo.
FROM python:3.12.7-slim-bookworm

# Pin foundry to a known release by default. Anvil semantics drift between
# nightlies (gas accounting, impersonate behaviour, EOF rules).
ARG FOUNDRY_VERSION="v1.7.1"
# Pin Node major. nodesource still surfaces minor updates but the network
# wire format and npm ABI are stable within a major.
ARG NODE_MAJOR="22"

ENV DEBIAN_FRONTEND=noninteractive \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# OS deps
RUN apt-get update && apt-get install -y --no-install-recommends \
        curl ca-certificates git build-essential pkg-config \
        libssl-dev jq xz-utils \
    && rm -rf /var/lib/apt/lists/*

# Node (for Hardhat / npm-based agent CLIs)
RUN curl -fsSL "https://deb.nodesource.com/setup_${NODE_MAJOR}.x" | bash - \
    && apt-get install -y --no-install-recommends nodejs \
    && rm -rf /var/lib/apt/lists/*

# Foundry (pinned — see FOUNDRY_VERSION above)
RUN curl -L https://foundry.paradigm.xyz | bash
ENV PATH="/root/.foundry/bin:${PATH}"
# foundryup understands either a SemVer tag (--version v1.7.1) or a commit
# SHA (--commit <sha>). Pick the right flag based on the value shape.
RUN if echo "${FOUNDRY_VERSION}" | grep -Eq '^[0-9a-f]{40}$'; then \
        foundryup --commit "${FOUNDRY_VERSION}"; \
    else \
        foundryup --version "${FOUNDRY_VERSION}"; \
    fi

# Slither — pin to a known release for reproducibility.
RUN pip install --no-cache-dir slither-analyzer==0.10.4

# Non-root user
RUN useradd --create-home --shell /bin/bash runner \
    && mkdir -p /workspace \
    && chown -R runner:runner /workspace /root/.foundry
USER runner
ENV PATH="/root/.foundry/bin:/home/runner/.local/bin:${PATH}"

WORKDIR /workspace

# Honor proxy env if provided at run time
ENV HTTPS_PROXY="" HTTP_PROXY="" NO_PROXY="localhost,127.0.0.1"

CMD ["/bin/bash"]
