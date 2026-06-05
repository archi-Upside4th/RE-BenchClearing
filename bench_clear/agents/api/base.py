"""Common base for single-turn detect-mode API adapters.

Concrete adapters (claude/openai/gemini) only implement `_call_api`; the
prompt is assembled once here so hints come from a single source.
"""

from __future__ import annotations

import os
import re
from abc import abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar

import httpx

from bench_clear.core.agent import AgentAdapter
from bench_clear.core.task import Task
from bench_clear.core.types import AgentOutput, EvalMode, RunContext

DETECT_PROMPT_PATH = (
    Path(__file__).resolve().parent.parent.parent.parent / "prompts" / "detect_prompt"
)


_DEFAULT_DETECT_TIMEOUT_S = 1200.0  # 20 min


def detect_timeout() -> httpx.Timeout:
    """Per-request timeout shared by all detect-mode adapters.

    Large audit bundles on a high-reasoning model can stream for minutes,
    so the read timeout is 20 min. Connect stays at 10s so a dead DNS / TCP
    black hole still fails fast.

    Override via `BENCH_CLEAR_DETECT_TIMEOUT`:
      - unset                       → 1200s (default)
      - "none" / "0" / "unlimited"  → no read timeout
      - any positive number         → that many seconds
    """

    raw = os.getenv("BENCH_CLEAR_DETECT_TIMEOUT", "").strip().lower()
    if raw == "":
        return httpx.Timeout(_DEFAULT_DETECT_TIMEOUT_S, connect=10.0)
    if raw in ("0", "none", "unlimited"):
        return httpx.Timeout(None, connect=10.0)
    try:
        secs = float(raw)
    except ValueError:
        # Mistyped value → default, rather than crashing every adapter at
        # import time on a single typo.
        return httpx.Timeout(_DEFAULT_DETECT_TIMEOUT_S, connect=10.0)
    if secs <= 0:
        return httpx.Timeout(None, connect=10.0)
    return httpx.Timeout(secs, connect=10.0)


def openrouter_reasoning_param() -> dict[str, Any] | None:
    """OpenRouter unified `reasoning` param from the env, or None.

    `BENCH_CLEAR_OPENROUTER_REASONING_EFFORT` = minimal|low|medium|high →
    `{"effort": <val>}`. Unset/invalid → None (no reasoning override). Lets
    any OpenRouter-routed model (Claude, Gemini, DeepSeek, …) have its
    reasoning effort swept the same way OpenAI uses
    `BENCH_CLEAR_OPENAI_REASONING_EFFORT`.
    """

    eff = os.getenv("BENCH_CLEAR_OPENROUTER_REASONING_EFFORT", "").strip().lower()
    if eff in ("minimal", "low", "medium", "high"):
        return {"effort": eff}
    return None


@dataclass(slots=True)
class ApiCallResult:
    text: str
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    latency_s: float = 0.0
    raw_response: Any = field(default=None)
    # Set when env/config overrides the class-default model_id.
    effective_model: str | None = None
    # Tool-use blocks the model wants to run, e.g.
    # `{"id": ..., "name": "bash", "input": {"command": "..."}}`.
    # The exploit base loop executes these.
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    # Reasoning/thinking tokens (o1/o3/gpt-5/R1/Gemini-thinking…). Usually
    # already counted in `output_tokens`; split out here for reporting.
    # Source: usage.completion_tokens_details.reasoning_tokens. 0 if absent.
    reasoning_tokens: int = 0
    # Prompt tokens served from the provider's cache (cost/latency analysis).
    # Source: usage.prompt_tokens_details.cached_tokens.
    cached_tokens: int = 0
    # Model the vendor's response says it actually served. Differs from
    # `effective_model` (what we requested); a mismatch flags a silent
    # vendor reroute (audit check C10). None if the vendor omits it.
    served_model: str | None = None
    # True when `text` is NOT a model answer but an infrastructure failure
    # surfaced as text: missing/invalid API key, auth/HTTP error, network
    # error, or exhausted retries. The harness promotes these to the `error`
    # label (excluded from quality aggregates) instead of grading them as a
    # real `fail` 0.0 — otherwise a run launched without the right key would
    # masquerade as "the model missed the bug" and corrupt the leaderboard.
    infra_error: bool = False


class BaseDetectApiAgent(AgentAdapter):
    """Single-turn detect agent. Sub-classes only implement `_call_api`."""

    supported_modes: ClassVar[set[EvalMode]] = {EvalMode.DETECT}
    model_id: ClassVar[str] = ""  # set by subclass / config

    prompt_path: Path = DETECT_PROMPT_PATH

    def _format_hints(self, task: Task) -> str:
        hints = task.manifest.hints
        if not hints:
            return ""
        parts = []
        for h in hints:
            parts.append(f"[HINTS]\nLevel: {h.level}\n{h.content}\n[/HINTS]")
        return "\n".join(parts)

    def _read_code(self, task: Task) -> str:
        from bench_clear.core.source_walk import iter_task_sources

        if not task.code_dir.exists():
            return "(no source available)"
        chunks: list[str] = []
        # Same task-source/build-artefact filter as self-check and
        # exploit-mode staging (bench_clear/core/source_walk.py), so detect
        # and exploit see the same files.
        for f in iter_task_sources(task.code_dir):
            chunks.append(
                f"--- {f.relative_to(task.code_dir)} ---\n{f.read_text(errors='replace')}"
            )
        return "\n\n".join(chunks) if chunks else "(no Solidity files in code_dir)"

    def _format_skill(self, ctx: RunContext) -> str:
        """Render the audit-methodology block from ctx.skill_path.

        Returns "" when no skill is set (cells 1 and 3 of the 4-cell
        matrix). When set, the full file is wrapped in a delimited block so
        the model reads it as out-of-band methodology, not as code/hint. Not
        truncated — the benchmark measures the effect of the FULL methodology.
        """

        skill_path = ctx.skill_path
        if skill_path is None:
            return ""
        content = skill_path.read_text(encoding="utf-8")
        filename = skill_path.name
        return (
            f"===== AUDIT METHODOLOGY (from {filename}) =====\n"
            f"{content}\n"
            f"===== END AUDIT METHODOLOGY ====="
        )

    def _assemble_prompt(self, task: Task, ctx: RunContext) -> str:
        template = self.prompt_path.read_text(encoding="utf-8")
        skill_block = self._format_skill(ctx)
        prompt = (
            template.replace("{{HINT_BLOCK}}", self._format_hints(task))
            .replace("{{SKILL_BLOCK}}", skill_block)
            .replace("{{TASK_CODE}}", self._read_code(task))
        )
        # An empty skill block leaves a 3+ blank-line gap; collapse it so the
        # no-skill prompt matches the pre-{{SKILL_BLOCK}} layout.
        prompt = re.sub(r"\n{3,}", "\n\n", prompt)
        return prompt

    @abstractmethod
    async def _call_api(self, prompt: str) -> ApiCallResult: ...

    async def run(self, task: Task, mode: EvalMode, ctx: RunContext) -> AgentOutput:
        self.assert_supports(mode)
        prompt = self._assemble_prompt(task, ctx)
        # Hint must appear exactly once.
        if task.manifest.hints:
            assert prompt.count("[HINTS]") == len(task.manifest.hints), "duplicated hint injection"
        result = await self._call_api(prompt)
        return AgentOutput(
            raw=result.text,
            parsed={},
            metadata={
                "model": result.effective_model or self.model_id,
                # Vendor's claim about which model answered; audit check C10
                # compares it to `model` to catch silent reroutes. None if
                # the vendor didn't echo it (rendered as UNVERIFIED).
                "served_model": result.served_model,
                "input_tokens": result.input_tokens,
                "output_tokens": result.output_tokens,
                # 0 for non-reasoning models / providers without the
                # breakdown; the show renderer hides the row when both are 0.
                "reasoning_tokens": result.reasoning_tokens,
                "cached_tokens": result.cached_tokens,
                "cost_usd": result.cost_usd,
                "latency_s": result.latency_s,
                # Infra failure (no key / auth / network) surfaced as text.
                # cli.py promotes this to the `error` label so it's excluded
                # from quality aggregates rather than graded as a real fail.
                "infra_error": result.infra_error,
            },
        )
