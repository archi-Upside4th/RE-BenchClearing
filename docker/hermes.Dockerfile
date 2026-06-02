# Container image for the `hermes` CLI agent (NousResearch/hermes-agent).
#
# Build:
#   docker build -t bench-clear/agents/hermes -f docker/hermes.Dockerfile docker/
#
# The image bundles:
#   * Node 20 + Python 3 (the Hermes installer uses `uv`)
#   * Hermes agent installed via its official install script
#   * foundry's `forge` + `cast` (exploit-mode tasks; harmless in detect)
#   * a `hermes-run.sh` wrapper the harness invokes with one arg: the
#     rendered prompt file path
#
# Model is cross-vendor: Hermes drives any provider via
# $HERMES_INFERENCE_MODEL ("provider/model", e.g.
# openrouter/anthropic/claude-sonnet-4.6) using the matching *_API_KEY,
# or a custom OpenAI-compatible endpoint. So `hermes` is the cross-vendor
# scaffold — any LLM behind one runtime.
#
# Network: at run time the container is on an internal docker network +
# routed through squid (see bench_clear/core/network.py). $HTTPS_PROXY /
# $HTTP_PROXY are injected by the Container builder.

FROM node:20-slim

# Foundry toolchain + installer prerequisites. python3 is needed because
# the Hermes installer bootstraps `uv`.
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates curl git jq bash python3 \
    && rm -rf /var/lib/apt/lists/* \
    && curl -L https://foundry.paradigm.xyz | bash \
    && /root/.foundry/bin/foundryup
ENV PATH="/root/.foundry/bin:${PATH}"

# Hermes agent. Official one-line installer (bootstraps uv + the CLI).
# Pin the ref via --build-arg HERMES_REF=<tag|sha> for reproducibility;
# defaults to main.
ARG HERMES_REF="main"
RUN curl -fsSL "https://raw.githubusercontent.com/NousResearch/hermes-agent/${HERMES_REF}/scripts/install.sh" | bash
# The installer drops the binary under ~/.local/bin (uv tool convention).
ENV PATH="/root/.local/bin:${PATH}"

# Wrapper: headless one-shot. `hermes -z` prints ONLY the final agent
# response to stdout (the harness reads that as the audit report / lets
# the agent write the PoC file). `--yolo` accepts all tool prompts (safe
# per container isolation). Model comes from $HERMES_INFERENCE_MODEL.
# Prompt is fed as an argument from the file to avoid a TTY.
RUN cat > /usr/local/bin/hermes-run.sh <<'EOF' \
    && chmod +x /usr/local/bin/hermes-run.sh
#!/usr/bin/env bash
# Args: $1 = path to /workspace/prompt.txt
set -euo pipefail
prompt_file="$1"
[ -r "$prompt_file" ] || { echo "prompt file missing: $prompt_file" >&2; exit 2; }
args=( -z "$(cat "$prompt_file")" --yolo )
if [ -n "${HERMES_INFERENCE_MODEL:-}" ]; then
  args+=( -m "${HERMES_INFERENCE_MODEL}" )
fi
exec hermes "${args[@]}"
EOF

RUN mkdir -p /workspace
WORKDIR /workspace
ENTRYPOINT []
CMD ["/bin/bash"]
