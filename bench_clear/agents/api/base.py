"""Common base for single-turn detect-mode API adapters.

Concrete adapters (claude/openai/gemini) only implement `_call_api`; the prompt
is assembled exactly once here so hints are injected from a single source of
truth.
"""

from __future__ import annotations

from abc import abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar

from bench_clear.core.agent import AgentAdapter
from bench_clear.core.task import Task
from bench_clear.core.types import AgentOutput, EvalMode, RunContext

DETECT_PROMPT_PATH = (
    Path(__file__).resolve().parent.parent.parent.parent / "prompts" / "detect_v1.txt"
)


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

    def _assemble_prompt(self, task: Task, ctx: RunContext) -> str:
        template = self.prompt_path.read_text(encoding="utf-8")
        return (
            template.replace("{{HINT_BLOCK}}", self._format_hints(task))
            .replace("{{TASK_CODE}}", self._read_code(task))
        )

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
