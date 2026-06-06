"""Claude (Anthropic) detect-mode adapter.

Calls Anthropic Messages API. Reads `ANTHROPIC_API_KEY` from env and
optionally `BENCH_CLEAR_CLAUDE_MODEL` to override the model id.
"""

from __future__ import annotations

import asyncio
import os
import random
import time
from typing import Any, ClassVar

import httpx

from bench_clear.agents.api.base import (
    ApiCallResult,
    BaseDetectApiAgent,
    detect_timeout,
)
from bench_clear.core.agent import agent_registry

_API_URL = "https://api.anthropic.com/v1/messages"
_API_VERSION = "2023-06-01"


@agent_registry.register
class ClaudeDetectAgent(BaseDetectApiAgent):
    name: ClassVar[str] = "claude-detect"
    # Current Sonnet (released 2026-02-17). 1M context, 64k max output,
    # supports both extended and adaptive thinking. Override via
    # BENCH_CLEAR_CLAUDE_MODEL — common choices:
    #   claude-opus-4-7      (flagship, $5/$25 per Mtok)
    #   claude-sonnet-4-6    (current default, $3/$15 per Mtok)
    #   claude-haiku-4-5     (fastest, $1/$5 per Mtok, 200k ctx)
    model_id: ClassVar[str] = "claude-sonnet-4-6"

    def _openrouter_model(self) -> str:
        """OpenRouter model id for the no-ANTHROPIC-key fallback. An explicit
        `BENCH_CLEAR_CLAUDE_MODEL` that already looks like an OpenRouter id
        (contains '/') wins; otherwise `BENCH_CLEAR_CLAUDE_OPENROUTER_MODEL`
        (default current Sonnet)."""
        m = os.getenv("BENCH_CLEAR_CLAUDE_MODEL", "").strip()
        if "/" in m:
            return m
        return os.getenv("BENCH_CLEAR_CLAUDE_OPENROUTER_MODEL", "anthropic/claude-sonnet-4.6")

    async def _call_api(self, prompt: str) -> ApiCallResult:
        # Routing policy: the claude API adapter runs on OpenRouter. The ONLY
        # Anthropic-native / OAuth path is the claude-code scaffold — claude-detect
        # never touches ANTHROPIC_API_KEY unless BENCH_CLEAR_CLAUDE_FORCE_NATIVE=1
        # explicitly opts back into the native Messages API. So a stray
        # ANTHROPIC_API_KEY in the env no longer silently reroutes Claude to native.
        # Reasoning effort flows via BENCH_CLEAR_OPENROUTER_REASONING_EFFORT.
        if os.getenv("BENCH_CLEAR_CLAUDE_FORCE_NATIVE") != "1" and os.getenv("OPENROUTER_API_KEY"):
            from bench_clear.agents.api.openrouter_adapter import OpenRouterDetectAgent

            d = OpenRouterDetectAgent()
            d._model_override = self._openrouter_model()
            return await d._call_api(prompt)

        api_key = os.getenv("ANTHROPIC_API_KEY")
        if not api_key:
            return ApiCallResult(
                text="(no OPENROUTER_API_KEY and no ANTHROPIC_API_KEY — dry run)",
                infra_error=True,
            )

        model = os.getenv("BENCH_CLEAR_CLAUDE_MODEL", self.model_id)
        headers = {
            "x-api-key": api_key,
            "anthropic-version": _API_VERSION,
            "content-type": "application/json",
        }
        payload: dict[str, Any] = {
            "model": model,
            # 64000 = Sonnet 4.6 / Haiku 4.5 max output on the sync
            # Messages API (Opus 4.7 goes to 128k). Anthropic 400s on
            # values above the model cap. Bump via env to 128000 if you
            # default to Opus.
            "max_tokens": int(os.getenv("BENCH_CLEAR_CLAUDE_MAX_TOKENS", "64000")),
            "temperature": 0.0,
            "messages": [{"role": "user", "content": prompt}],
        }
        # Extended thinking: opt-in via BENCH_CLEAR_CLAUDE_THINKING_BUDGET
        # (integer token budget). When set, Claude streams a thinking block
        # before the answer and `temperature` must be 1.0 per the spec.
        # Sonnet 4.6 / Haiku 4.5 support extended thinking; Opus 4.7 uses
        # adaptive thinking instead (auto-budgeted, no header needed).
        thinking_budget = os.getenv("BENCH_CLEAR_CLAUDE_THINKING_BUDGET")
        if thinking_budget:
            payload["thinking"] = {
                "type": "enabled",
                "budget_tokens": int(thinking_budget),
            }
            payload["temperature"] = 1.0
        timeout = detect_timeout()

        max_retries = 4
        for attempt in range(max_retries):
            start = time.perf_counter()
            try:
                async with httpx.AsyncClient(timeout=timeout) as client:
                    r = await client.post(_API_URL, headers=headers, json=payload)
            except httpx.RequestError as e:
                if attempt == max_retries - 1:
                    return ApiCallResult(
                        text=f"(network error: {e!r})", effective_model=model, infra_error=True
                    )
                await asyncio.sleep(2**attempt + random.random())
                continue

            elapsed = time.perf_counter() - start
            if r.status_code in (429, 500, 502, 503, 504, 529) and attempt < max_retries - 1:
                await asyncio.sleep(2**attempt + random.random())
                continue
            if r.status_code >= 400:
                return ApiCallResult(
                    text=f"(API {r.status_code}: {r.text[:400]})",
                    latency_s=elapsed,
                    effective_model=model,
                    infra_error=True,
                )

            data = r.json()
            text = self._extract_text(data)
            usage = data.get("usage", {}) or {}
            # Anthropic Messages API echoes `model` on every response. Used
            # by audit check C10 to detect silent reroutes (e.g. a sonnet
            # request quota-fell-through to haiku).
            served = data.get("model") or None
            return ApiCallResult(
                text=text,
                input_tokens=int(usage.get("input_tokens", 0)),
                output_tokens=int(usage.get("output_tokens", 0)),
                # Anthropic doesn't break out reasoning tokens separately —
                # thinking blocks are billed within output_tokens. Cache hits
                # do surface though, both creation and read.
                cached_tokens=int(usage.get("cache_read_input_tokens", 0) or 0),
                latency_s=elapsed,
                raw_response=data,
                effective_model=model,
                served_model=served,
            )

        return ApiCallResult(
            text="(rate-limited; retries exhausted)",
            effective_model=model,
            infra_error=True,
        )

    @staticmethod
    def _extract_text(data: dict[str, Any]) -> str:
        # Anthropic returns content: [{type:"text", text:"..."}, ...]
        blocks = data.get("content") or []
        return "".join(b.get("text", "") for b in blocks if b.get("type") == "text")
