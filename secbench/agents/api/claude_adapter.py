"""Claude (Anthropic) detect-mode adapter.

Reads model id + endpoint from configs/models.yaml. Code-only stub for now;
real HTTP calls happen in a follow-up patch.
"""

from __future__ import annotations

import os
from typing import ClassVar

from secbench.agents.api.base import ApiCallResult, BaseDetectApiAgent
from secbench.core.agent import agent_registry


@agent_registry.register
class ClaudeDetectAgent(BaseDetectApiAgent):
    name: ClassVar[str] = "claude-detect"
    model_id: ClassVar[str] = "claude-sonnet-4"  # overridden by configs/models.yaml at runtime

    async def _call_api(self, prompt: str) -> ApiCallResult:
        # Real impl: anthropic.AsyncAnthropic(...).messages.create(...).
        # We avoid hardcoding model behavior here; the harness should inject
        # an httpx-based wrapper that respects HTTPS_PROXY.
        key = os.getenv("ANTHROPIC_API_KEY")
        if not key:
            return ApiCallResult(text="(no ANTHROPIC_API_KEY set — dry run)")
        # Placeholder: production code would call the Anthropic API here.
        return ApiCallResult(text="(claude API call not yet wired)")
