# Container image for the `codex-cli` agent.
#
# Build:
#   docker build -t bench-clear/agents/codex \
#     -f docker/codex.Dockerfile docker/
#
# Bundles:
#   * Node 20 (Codex CLI requires Node 18+)
#   * @openai/codex installed globally
#   * foundry (`forge`, `cast`) — same exploit-mode-ready toolchain
#   * `codex-run.sh` wrapper invoked by the harness with the prompt
#     file path as the single argument
#
# Auth: OPENAI_API_KEY is injected at run time via configs/cli_agents.yaml
# `extra_env`. The CLI's interactive `codex login --device-auth` flow is
# not used in container — API key is sufficient.

FROM node:20-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates curl git jq bash \
    && rm -rf /var/lib/apt/lists/* \
    && curl -L https://foundry.paradigm.xyz | bash \
    && /root/.foundry/bin/foundryup
ENV PATH="/root/.foundry/bin:${PATH}"

# OpenAI Codex CLI. Pinning major-only; minor/patch float.
RUN npm install -g @openai/codex

# Wrapper: read the prompt file and pass it to `codex exec --full-auto`.
# `--full-auto` skips all approval prompts (safe per container isolation).
# CODEX_MODEL env (default gpt-5.5 per cli_agents.yaml) pins the model.
RUN cat > /usr/local/bin/codex-run.sh <<'EOF' \
    && chmod +x /usr/local/bin/codex-run.sh
#!/usr/bin/env bash
# Args: $1 = path to /workspace/prompt.txt
set -euo pipefail
prompt_file="$1"
[ -r "$prompt_file" ] || { echo "prompt file missing: $prompt_file" >&2; exit 2; }
prompt="$(cat "$prompt_file")"
model_arg=()
if [ -n "${CODEX_MODEL:-}" ]; then
  model_arg=(--model "$CODEX_MODEL")
fi
# `--json` makes stdout a JSONL event stream (thread.started,
# turn.started, item.*, turn.completed, ...). The adapter parses the
# turn.completed event for token usage. The agent's audit report
# still goes to /workspace/audit.md via the agent's file-write tool.
codex exec --full-auto --json "${model_arg[@]}" "$prompt"
EOF

WORKDIR /workspace
ENTRYPOINT []
CMD ["/bin/bash"]
