"""OpenAI detect-mode adapter — chat completions endpoint."""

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

_API_URL = "https://api.openai.com/v1/chat/completions"


@agent_registry.register
class OpenAIDetectAgent(BaseDetectApiAgent):
    name: ClassVar[str] = "openai-detect"
    # gpt-5.5 is the current flagship (released 2026-04-24). 1M context,
    # 128k max output. Override via BENCH_CLEAR_OPENAI_MODEL if you want
    # gpt-5.5-pro, gpt-5.4-mini, gpt-5.4-nano, or a dated snapshot.
    model_id: ClassVar[str] = "gpt-5.5"

    async def _call_api(self, prompt: str) -> ApiCallResult:
        api_key = os.getenv("OPENAI_API_KEY")
        if not api_key:
            return ApiCallResult(text="(no OPENAI_API_KEY set — dry run)")

        model = os.getenv("BENCH_CLEAR_OPENAI_MODEL", self.model_id)
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }
        # `max_completion_tokens` is the new spelling required by GPT-5 /
        # o1 / o3 reasoning models — they 400 on the legacy `max_tokens`.
        # Older models still accept it (the spec says it shadows max_tokens
        # going forward), so unconditional use is the safe default.
        # NB: reasoning tokens count against this cap on reasoning models,
        # so 8192 is a floor; bump via env if `medium`/`high` effort starves
        # the visible answer.
        payload: dict[str, Any] = {
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
            # 128000 = gpt-5.5 / gpt-5.4-mini / gpt-5.4-nano max output.
            # OpenAI 400s on values above the model's true cap (NO silent
            # clamp), so this is the highest "won't reject" value across
            # current frontier models. Override via env if you run a
            # smaller-output model (or for cost control).
            "max_completion_tokens": int(
                os.getenv("BENCH_CLEAR_OPENAI_MAX_TOKENS", "128000")
            ),
        }
        # temperature: GPT-5 / 5.5 / o1 / o3 reasoning models 400 on any
        # value other than 1.0 ("Unsupported value: 'temperature' does not
        # support 0 with this model. Only the default (1) value is
        # supported."). Reasoning models control determinism via
        # reasoning_effort + seed, not temperature. So: only send
        # temperature if the user explicitly opts in via env (for use
        # against non-reasoning models like gpt-4o that still accept it).
        temp = os.getenv("BENCH_CLEAR_OPENAI_TEMPERATURE")
        if temp is not None:
            payload["temperature"] = float(temp)
        # reasoning_effort: gpt-5.5 supports {none, low, medium, high, xhigh}
        # with medium as default. gpt-5.1 defaults to `none` (no reasoning).
        # Only inject when the user explicitly opts in via env so we don't
        # 400 on non-reasoning models that reject the param.
        effort = os.getenv("BENCH_CLEAR_OPENAI_REASONING_EFFORT")
        if effort:
            payload["reasoning_effort"] = effort
        timeout = detect_timeout()

        max_retries = 4
        for attempt in range(max_retries):
            start = time.perf_counter()
            try:
                async with httpx.AsyncClient(timeout=timeout) as client:
                    r = await client.post(_API_URL, headers=headers, json=payload)
            except httpx.RequestError as e:
                if attempt == max_retries - 1:
                    return ApiCallResult(text=f"(network error: {e!r})", effective_model=model)
                await asyncio.sleep(2**attempt + random.random())
                continue

            elapsed = time.perf_counter() - start
            if r.status_code in (429, 500, 502, 503, 504) and attempt < max_retries - 1:
                await asyncio.sleep(2**attempt + random.random())
                continue
            if r.status_code >= 400:
                return ApiCallResult(
                    text=f"(API {r.status_code}: {r.text[:400]})",
                    latency_s=elapsed,
                    effective_model=model,
                )

            data = r.json()
            text = self._extract_text(data)
            usage = data.get("usage", {}) or {}
            ctd = usage.get("completion_tokens_details") or {}
            ptd = usage.get("prompt_tokens_details") or {}
            # OpenAI chat/completions echoes the resolved snapshot id in
            # `model` (often a dated suffix like "gpt-5.5-2026-04-24" for
            # the family alias we requested). C10 substring match accepts
            # that as a non-mismatch.
            served = data.get("model") or None
            return ApiCallResult(
                text=text,
                input_tokens=int(usage.get("prompt_tokens", 0)),
                output_tokens=int(usage.get("completion_tokens", 0)),
                # o1 / o3 / gpt-5 reasoning models populate these
                # sub-objects; non-reasoning models leave them at 0.
                reasoning_tokens=int(ctd.get("reasoning_tokens", 0) or 0),
                cached_tokens=int(ptd.get("cached_tokens", 0) or 0),
                latency_s=elapsed,
                raw_response=data,
                effective_model=model,
                served_model=served,
            )

        return ApiCallResult(
            text="(rate-limited; retries exhausted)", effective_model=model
        )

    @staticmethod
    def _extract_text(data: dict[str, Any]) -> str:
        choices = data.get("choices") or []
        if not choices:
            return ""
        msg = choices[0].get("message") or {}
        return str(msg.get("content") or "")
