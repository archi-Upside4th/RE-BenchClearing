# Adding an agent

Three flavours:

## 1. API-based detect agent

Subclass `secbench.agents.api.base.BaseDetectApiAgent` and implement
`_call_api(prompt)`. Set `name` and `model_id` (the latter is overridden by
`configs/models.yaml` at runtime). Register via the `@agent_registry.register`
decorator. Prompt assembly (including hints + skills) is handled by the base.

## 2. API-based exploit agent

Subclass `secbench.agents.api.exploit_base.BaseExploitApiAgent` and implement
`_call_api(system, history, turn)`. The base takes care of:
- max_turns loop
- per-turn budget `check_and_charge` + `reconcile`
- system prompt assembly with `{{SKILL_BLOCK}}` / `{{HINT_BLOCK}}` / wallet info
- termination via "DONE"

## 3. CLI agent

Subclass `secbench.agents.cli.base.BaseCliAgent`. Provide a `CliAgentConfig`
from `configs/cli_agents.yaml`. Build a Dockerfile under `docker/agents/`.

Never hardcode CLI flags in Python — keep them in `configs/cli_agents.yaml` so
the harness stays vendor-neutral. Before adding a Claude Code adapter, confirm
the current tool-restriction flag spelling against the CLI's `--help`.
