# Agent + grader base image.
# Build with: docker build -f docker/runner.Dockerfile -t bench-clear/runner
# Override foundry version with: --build-arg FOUNDRY_VERSION=<tag-or-sha>
# (e.g. --build-arg FOUNDRY_VERSION=v1.7.1, or a 40-char commit SHA).

FROM python:3.12-slim

# Pin foundry to a known release by default. Reproducibility requires this:
# anvil semantics drift between nightlies (gas accounting, impersonate
# behaviour, EOF rules). If you need a different version, override at build
# time — don't change the default casually.
ARG FOUNDRY_VERSION="v1.7.1"

ENV DEBIAN_FRONTEND=noninteractive \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# OS deps
RUN apt-get update && apt-get install -y --no-install-recommends \
        curl ca-certificates git build-essential pkg-config \
        libssl-dev jq xz-utils \
    && rm -rf /var/lib/apt/lists/*

# Node 22 (for Hardhat / npm-based agent CLIs)
RUN curl -fsSL https://deb.nodesource.com/setup_22.x | bash - \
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
