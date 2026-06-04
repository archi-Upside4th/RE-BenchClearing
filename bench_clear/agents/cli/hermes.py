"""Hermes CLI agent adapter (NousResearch/hermes-agent).

Hermes is a cross-vendor scaffold: one runtime, any LLM, selected via
`$HERMES_INFERENCE_MODEL` ("provider/model", e.g.
openrouter/anthropic/claude-sonnet-4.6) with the matching *_API_KEY, or a
custom OpenAI-compatible endpoint. So pairing a model with Hermes needs no
gateway — it's native.

Headless contract (`docker/hermes.Dockerfile` → hermes-run.sh):
`hermes -z` prints ONLY the final response to stdout. For detect the
prompt asks the agent to write `/workspace/audit.md`; if it instead just
prints the report, BaseCliAgent's stdout fallback (`raw = file or stdout`)
captures it. For exploit the agent must write
`/workspace/poc/Exploit.s.sol` via its file tools. No structured tool-use
stream, so there are no per-tool dashboard events — only the transcript.
"""

from __future__ import annotations

from typing import Any, ClassVar

from bench_clear.agents.cli._detect_prompt import render_cli_detect_prompt
from bench_clear.agents.cli._exploit_prompt import render_cli_exploit_prompt
from bench_clear.agents.cli.base import BaseCliAgent
from bench_clear.core.agent import agent_registry
from bench_clear.core.task import Task
from bench_clear.core.types import AgentOutput, EvalMode, RunContext, UnsupportedModeError

# Hermes' `HERMES_INFERENCE_MODEL` is "<provider>/<model...>". The FIRST
# segment selects the provider, which fixes the API key that must be present
# (Hermes drives that vendor natively). A custom OpenAI-compatible endpoint
# (HERMES_CUSTOM_ENDPOINT) carries its own auth and bypasses this check.
# NB: the OpenAI-direct provider in Hermes is literally `openai-api` (not
# `openai`) — `openai` is not a routable provider and silently misroutes to
# OpenRouter. The preset/env value must therefore be `openai-api/<model>`.
_PROVIDER_KEY: dict[str, str] = {
    "openrouter": "OPENROUTER_API_KEY",
    "openai-api": "OPENAI_API_KEY",
    "anthropic": "ANTHROPIC_API_KEY",
}


@agent_registry.register
class HermesAgent(BaseCliAgent):
    name: ClassVar[str] = "hermes"

    async def run(self, task: Task, mode: EvalMode, ctx: RunContext) -> AgentOutput:
        # Preflight BEFORE spinning the container: Hermes is cross-vendor and
        # depends entirely on HERMES_INFERENCE_MODEL + the matching provider
        # key. Without them the in-container `hermes` binary exits non-zero
        # with empty output — a cryptic failure. Fail fast here with an
        # actionable message instead; cli.py finalizes the run gracefully
        # (run_end + `error` label) rather than crashing.
        self._preflight_model_and_key()
        return await super().run(task, mode, ctx)

    def _preflight_model_and_key(self) -> None:
        env = self._resolved_extra_env
        model = (env.get("HERMES_INFERENCE_MODEL") or "").strip()
        if not model:
            raise RuntimeError(
                "hermes: HERMES_INFERENCE_MODEL is not set. Pick a model "
                "interactively on a TTY, or set it explicitly — e.g. "
                "HERMES_INFERENCE_MODEL=openai-api/gpt-5.5 "
                "(curated presets in configs/hermes_models.yaml)."
            )
        # A custom OpenAI-compatible endpoint handles its own auth.
        if (env.get("HERMES_CUSTOM_ENDPOINT") or "").strip():
            return
        provider = model.split("/", 1)[0].lower()
        key_var = _PROVIDER_KEY.get(provider)
        # Unknown provider prefix → don't hard-fail (forward-compat: Hermes may
        # support a vendor we don't map yet); only enforce keys we know about.
        if key_var and not (env.get(key_var) or "").strip():
            raise RuntimeError(
                f"hermes: model {model!r} routes through '{provider}', which "
                f"requires {key_var}, but it is empty. Set {key_var} (or use "
                "HERMES_CUSTOM_ENDPOINT for a self-hosted backend)."
            )

    def _model_name(self) -> str | None:
        # Report the backing LLM so Hermes lands in the (scaffold × model)
        # leaderboard correctly. Without this Hermes showed `model=None`.
        return (self._resolved_extra_env.get("HERMES_INFERENCE_MODEL") or "").strip() or None

    def _render_prompt(self, task: Task, ctx: RunContext, mode: EvalMode) -> str:
        if mode == EvalMode.DETECT:
            return self._render_detect_prompt(task, ctx)
        if mode == EvalMode.EXPLOIT:
            return self._render_exploit_prompt(task, ctx)
        raise UnsupportedModeError(f"hermes does not support mode={mode}")

    def _render_detect_prompt(self, task: Task, ctx: RunContext) -> str:
        # Shared detect body across CLI scaffolds — see _detect_prompt.py.
        return render_cli_detect_prompt(task, ctx)

    def _render_exploit_prompt(self, task: Task, ctx: RunContext) -> str:
        # Shared exploit body; identical across CLI scaffolds.
        return render_cli_exploit_prompt(task, ctx, vendor="hermes")

    def _parse_output(self, stdout: str) -> dict[str, Any]:
        return {"stdout": stdout[:200]}
