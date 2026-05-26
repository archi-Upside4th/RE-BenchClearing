# Container image for the `claude-code` CLI agent.
#
# Build:
#   docker build -t bench-clear/agents/claude-code \
#     -f docker/claude-code.Dockerfile docker/
#
# The image bundles:
#   * Node 20 (Claude Code CLI requires Node 18+; 20 is the current LTS)
#   * @anthropic-ai/claude-code installed globally
#   * foundry's `forge` + `cast` (needed for exploit-mode tasks; harmless
#     to ship in the detect-only image so we don't maintain two)
#   * a tiny `claude-run.sh` wrapper that the harness invokes with one
#     argument: the path to the rendered prompt file
#
# Network: at run time the container is on an internal docker network +
# routed through squid (see bench_clear/core/network.py). $HTTPS_PROXY /
# $HTTP_PROXY are injected by the Container builder. claude-code respects
# those env vars natively (Node + undici).

FROM node:20-slim

# Foundry toolchain — install before npm so any rebuilds of the JS
# package don't invalidate the apt layer.
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates curl git jq bash \
    && rm -rf /var/lib/apt/lists/* \
    && curl -L https://foundry.paradigm.xyz | bash \
    && /root/.foundry/bin/foundryup
ENV PATH="/root/.foundry/bin:${PATH}"

# Claude Code CLI. Pinning a major-only floor; minor/patch float so the
# image stays current as Anthropic ships fixes. Re-build the image to
# pick up a newer Claude Code release.
RUN npm install -g @anthropic-ai/claude-code

# Wrapper: read the prompt file and pipe it to `claude --print`. The
# `--dangerously-skip-permissions` flag is safe ONLY because the
# container is network-isolated to the squid allowlist + has a
# read-only source mount; see configs/cli_agents.yaml security note.
RUN cat > /usr/local/bin/claude-run.sh <<'EOF' \
    && chmod +x /usr/local/bin/claude-run.sh
#!/usr/bin/env bash
# Args: $1 = path to /workspace/prompt.txt
set -euo pipefail
prompt_file="$1"
[ -r "$prompt_file" ] || { echo "prompt file missing: $prompt_file" >&2; exit 2; }
# `--print` exits after one non-interactive turn.
# `--dangerously-skip-permissions` accepts all tool prompts (safe per
# container isolation).
# `--output-format json` makes stdout a single JSON object with
# `result`, `usage`, `session_id`, `total_cost_usd`. The adapter
# parses this for token counts; the agent's audit report still goes
# to /workspace/audit.md via the Write tool as the prompt instructs.
# `--max-turns ${CLAUDE_MAX_TURNS:-30}` caps the agent's tool-use loop so
# pathological cases (model trapped in a search/edit cycle, unbounded
# sub-agent spawning) terminate before the 20-min container timeout
# fires. Default 30 covers complex multi-file audits with margin;
# override at run time via env if needed.
# Prompt is fed via stdin to avoid argv-length limits on big audits.
cat "$prompt_file" | claude --print --dangerously-skip-permissions --output-format json --max-turns "${CLAUDE_MAX_TURNS:-30}"
EOF

# Claude Code 2.x refuses `--dangerously-skip-permissions` when running
# as uid 0. The `node` user (uid 1000) is pre-baked into the
# node:20-slim base image — reuse it instead of creating a new account.
# /workspace needs to be writable by `node` so the harness's docker-exec
# (writing /workspace/prompt.txt) and `claude` (writing
# /workspace/audit.md via the Write tool) both succeed. The harness's
# bind mount of /workspace/code stays read-only — that ownership is
# separate and unaffected.
RUN mkdir -p /workspace && chown -R node:node /workspace
USER node
WORKDIR /workspace
ENTRYPOINT []
CMD ["/bin/bash"]
