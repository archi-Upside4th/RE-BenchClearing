# Agent + grader base image.
# Build with: docker build -f docker/runner.Dockerfile -t bench-clear/runner --build-arg FOUNDRY_SHA=<sha> .

FROM python:3.12-slim

ARG FOUNDRY_SHA=""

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

# Foundry (pinned commit via FOUNDRY_SHA build arg)
RUN curl -L https://foundry.paradigm.xyz | bash
ENV PATH="/root/.foundry/bin:${PATH}"
RUN foundryup ${FOUNDRY_SHA:+--commit ${FOUNDRY_SHA}}

# Slither
RUN pip install --no-cache-dir slither-analyzer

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
