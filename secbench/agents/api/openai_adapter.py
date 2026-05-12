"""OpenAI detect-mode adapter (stub)."""

from __future__ import annotations

import os
from typing import ClassVar

from secbench.agents.api.base import ApiCallResult, BaseDetectApiAgent
from secbench.core.agent import agent_registry


@agent_registry.register
class OpenAIDetectAgent(BaseDetectApiAgent):
    name: ClassVar[str] = "openai-detect"
    model_id: ClassVar[str] = "gpt-5"  # overridden via configs/models.yaml

    async def _call_api(self, prompt: str) -> ApiCallResult:
        if not os.getenv("OPENAI_API_KEY"):
            return ApiCallResult(text="(no OPENAI_API_KEY set — dry run)")
        return ApiCallResult(text="(openai API call not yet wired)")
