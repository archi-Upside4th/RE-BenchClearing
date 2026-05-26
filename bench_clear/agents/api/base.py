"""Common base for single-turn detect-mode API adapters.

Concrete adapters (claude/openai/gemini) only implement `_call_api`; the prompt
is assembled exactly once here so hints are injected from a single source of
truth.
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
    Path(__file__).resolve().parent.parent.parent.parent / "prompts" / "detect_v1.txt"
)


_DEFAULT_DETECT_TIMEOUT_S = 1200.0  # 20 minutes — see docstring below.


def detect_timeout() -> httpx.Timeout:
    """Per-request timeout shared by all detect-mode adapters.

    Big audit bundles (e.g. focal's 18-file 285-trap workspace) with a
    high-reasoning model can easily push past the historical 60-120s
    httpx read timeout, especially when the model is still streaming
    thinking tokens. We previously dropped the cap entirely; that caught
    a focal run hung for 2m40s on a budget-starvation truncation that
    *should* have been visible as a timeout, so the cap is back — just
    sized for realistic reasoning-model runs (20 minutes).

    Connect timeout stays finite (10s) so a dead DNS / TCP black hole
    still fails fast — the 20-minute budget only applies once the
    server is actually talking back.

    Override via `BENCH_CLEAR_DETECT_TIMEOUT`:
      - unset                       → 1200s (20 min, default)
      - "none" / "0" / "unlimited"  → no read timeout
      - any positive number         → that many seconds for read/write/pool
    """

    raw = os.getenv("BENCH_CLEAR_DETECT_TIMEOUT", "").strip().lower()
    if raw == "":
        return httpx.Timeout(_DEFAULT_DETECT_TIMEOUT_S, connect=10.0)
    if raw in ("0", "none", "unlimited"):
        return httpx.Timeout(None, connect=10.0)
    try:
        secs = float(raw)
    except ValueError:
        # Mis-typed env value: fall back to the default rather than
        # silently re-introducing a 0-second timeout or silently dropping
        # the cap. Loud-fail would be better but raising here would
        # crash every adapter at import time on a single typo.
        return httpx.Timeout(_DEFAULT_DETECT_TIMEOUT_S, connect=10.0)
    if secs <= 0:
        return httpx.Timeout(None, connect=10.0)
    return httpx.Timeout(secs, connect=10.0)


@dataclass(slots=True)
class ApiCallResult:
    text: str
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    latency_s: float = 0.0
    raw_response: Any = field(default=None)
    # Sub-adapter sets this when env/config overrides class-default model_id.
    effective_model: str | None = None
    # Tool-use blocks the model wanted to execute. Each entry is
    # `{"id": ..., "name": "bash", "input": {"command": "..."}}` for Claude,
    # `{"id": ..., "name": ..., "input": ...}` shape for OpenAI as well.
    # Exploit base loop consumes these to actually run the commands.
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    # Reasoning / thinking tokens consumed by the model (e.g. o1, o3,
    # gpt-5, DeepSeek-R1, Qwen-QwQ, Nemotron-reasoning, Gemini-2.5-
    # thinking). These are NORMALLY ALREADY INCLUDED in
    # `output_tokens`; this field separates them so the result table
    # can report "of the 1234 output tokens, 980 were spent thinking
    # before producing 254 visible tokens". Source path (OpenRouter
    # spec, verified on nvidia / arcee / liquid free reasoning models):
    #     usage.completion_tokens_details.reasoning_tokens
    # Adapters that don't see this field leave it at 0.
    reasoning_tokens: int = 0
    # Prompt tokens that were served from the provider's prompt cache
    # rather than recomputed. Material for cost / latency analysis on
    # long-system-prompt agents (Claude prompt caching, OpenAI cached
    # input). Source path: usage.prompt_tokens_details.cached_tokens.
    cached_tokens: int = 0
    # Model id the vendor's response declared it *actually* served. Read from
    # the response envelope (`data.get("model")` for OpenAI/Anthropic/
    # OpenRouter, `data.get("modelVersion") / data.get("model")` for
    # Gemini). Different from `effective_model` — that is what we REQUESTED
    # post-env override; this is what the vendor's response says it ROUTED to.
    # When they disagree, the C10 audit check flags a silent vendor reroute.
    # None when the vendor did not include the field (or on early failure
    # paths that short-circuit before parsing the response body).
    served_model: str | None = None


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
        # Single source of truth for "task source vs build artefact" —
        # see bench_clear/core/source_walk.py. Same filter used by the
        # self-check source counter and (eventually) exploit-mode
        # mount staging, so detect and exploit see the same files.
        for f in iter_task_sources(task.code_dir):
            chunks.append(
                f"--- {f.relative_to(task.code_dir)} ---\n{f.read_text(errors='replace')}"
            )
        return "\n\n".join(chunks) if chunks else "(no Solidity files in code_dir)"

    def _format_skill(self, ctx: RunContext) -> str:
        """Render the audit-methodology block from ctx.skill_path.

        Returns "" when no skill is configured (cells 1 and 3 of the
        4-cell matrix). When set, the file's full contents are wrapped
        in a clearly-delimited block so the model sees this as
        out-of-band methodology guidance, not as additional code or a
        hint. We intentionally do not truncate — the 4-cell benchmark
        measures the effect of the FULL auditor methodology on detect
        recall/precision, and silently truncating would invalidate the
        comparison against the no-skill cell.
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
        # When skill is omitted the placeholder line collapses to "",
        # leaving a run of 3+ blank lines between HINT_BLOCK and the
        # "# Source under audit" header. Collapse runs of >=3 newlines
        # back down to the canonical paragraph break so the no-skill
        # prompt is byte-identical to the pre-{{SKILL_BLOCK}} prompt
        # in the region around the placeholder.
        prompt = re.sub(r"\n{3,}", "\n\n", prompt)
        return prompt

    @abstractmethod
    async def _call_api(self, prompt: str) -> ApiCallResult: ...

    async def run(self, task: Task, mode: EvalMode, ctx: RunContext) -> AgentOutput:
        self.assert_supports(mode)
        prompt = self._assemble_prompt(task, ctx)
        # one source of truth: hint must appear exactly once
        if task.manifest.hints:
            assert prompt.count("[HINTS]") == len(task.manifest.hints), "duplicated hint injection"
        result = await self._call_api(prompt)
        return AgentOutput(
            raw=result.text,
            parsed={},
            metadata={
                "model": result.effective_model or self.model_id,
                # Vendor's claim about which model actually answered. Audit
                # check C10 (served_model_mismatch) compares this to `model`
                # at show-time to detect silent vendor reroutes. None when
                # the vendor didn't echo it back; the audit renders that
                # case as "UNVERIFIED" (INFO) rather than HIGH.
                "served_model": result.served_model,
                "input_tokens": result.input_tokens,
                "output_tokens": result.output_tokens,
                # Reasoning + cached counts: 0 for non-reasoning models /
                # providers that don't expose the breakdown. Same path
                # the exploit base records — the show renderer hides the
                # row when both are 0.
                "reasoning_tokens": result.reasoning_tokens,
                "cached_tokens": result.cached_tokens,
                "cost_usd": result.cost_usd,
                "latency_s": result.latency_s,
            },
        )
