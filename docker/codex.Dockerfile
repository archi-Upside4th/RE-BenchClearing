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

# Codex CLI 0.130+ no longer reads OPENAI_API_KEY directly — the
# Responses API call sends no Authorization header unless we explicitly
# do an API-key login first (writes ~/.codex/auth.json inside this
# container; container is per-run, no credential persistence on host).
if [ -n "${OPENAI_API_KEY:-}" ]; then
  if ! printf "%s" "$OPENAI_API_KEY" | codex login --with-api-key >/dev/null 2>&1; then
    echo "codex API-key login failed" >&2
    exit 2
  fi
fi

prompt="$(cat "$prompt_file")"
model_arg=()
if [ -n "${CODEX_MODEL:-}" ]; then
  model_arg=(--model "$CODEX_MODEL")
fi

# Flags rationale:
#  --dangerously-bypass-approvals-and-sandbox
#       Codex's internal bwrap sandbox tries to create a nested
#       unprivileged Linux namespace, which Docker Desktop's VM
#       blocks ("bwrap: No permissions to create a new namespace").
#       Without bypass the agent can't read /workspace/code or write
#       /workspace/audit.md. Our docker container + squid network
#       policy is the real isolation boundary — we don't need
#       codex's inner sandbox on top.
#  --skip-git-repo-check
#       /workspace is a bind mount, not a git repo from codex's
#       point of view → it refuses to run without this.
#  --disable browser_use, browser_use_external, computer_use,
#  image_generation, tool_search, tool_suggest
#       Benchmark contamination control: codex must NOT silently
#       fall through to web search / browser tools to fetch the
#       answer. Restrict it to shell + file tools against
#       /workspace/code.
#  --json
#       JSONL stdout (turn.completed carries usage tokens we parse).
codex exec \
  --dangerously-bypass-approvals-and-sandbox \
  --skip-git-repo-check \
  --disable browser_use \
  --disable browser_use_external \
  --disable computer_use \
  --disable image_generation \
  --disable tool_search \
  --disable tool_suggest \
  --json \
  "${model_arg[@]}" \
  "$prompt"
EOF

WORKDIR /workspace
ENTRYPOINT []
CMD ["/bin/bash"]
