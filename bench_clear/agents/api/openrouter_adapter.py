"""OpenRouter detect-mode adapter (OpenAI-compatible API).

OpenRouter routes a single API key to many model providers. Free tier models
exist (model id ends with `:free`). The harness reads `OPENROUTER_API_KEY`
from `.env` and `BENCH_CLEAR_OPENROUTER_MODEL` to choose the routed model.

When the harness is running with `--network blocked`, all httpx traffic
passes through the per-run squid sidecar, which must allow `openrouter.ai`
in `configs/proxy_allowlist.yaml`.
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
    openrouter_reasoning_param,
)
from bench_clear.core.agent import agent_registry

_BASE_URL = "https://openrouter.ai/api/v1"


@agent_registry.register
class OpenRouterDetectAgent(BaseDetectApiAgent):
    name: ClassVar[str] = "openrouter-detect"
    # default points at a strong free-tier OpenAI-architecture model. Override
    # via BENCH_CLEAR_OPENROUTER_MODEL in .env.
    model_id: ClassVar[str] = "openai/gpt-oss-120b:free"
    # When another adapter (e.g. claude-detect / gemini-detect) delegates here
    # as its "no native key → OpenRouter" fallback, it sets this to pin the
    # routed model id, bypassing BENCH_CLEAR_OPENROUTER_MODEL. None = normal.
    _model_override: str | None = None

    async def _call_api(self, prompt: str) -> ApiCallResult:
        api_key = os.getenv("OPENROUTER_API_KEY")
        if not api_key:
            return ApiCallResult(text="(no OPENROUTER_API_KEY set — dry run)", infra_error=True)

        model = self._model_override or os.getenv("BENCH_CLEAR_OPENROUTER_MODEL", self.model_id)
        url = f"{_BASE_URL}/chat/completions"
        # 32768 = safe across most free-tier routed models. OpenRouter
        # passes through to the underlying provider, so the cap is
        # route-dependent; some free reasoning models reject larger
        # values. Bump via env when running a specific model that
        # supports more.
        max_tok = int(os.getenv("BENCH_CLEAR_OPENROUTER_MAX_TOKENS", "32768"))
        payload: dict[str, Any] = {
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0.0,
            "max_tokens": max_tok,
        }
        reasoning = openrouter_reasoning_param()
        if reasoning is not None:
            payload["reasoning"] = reasoning
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            # OpenRouter best-practice headers — optional but help with attribution
            "HTTP-Referer": "https://github.com/archi-Upside4th/bench-clear",
            "X-Title": "bench_clear",
        }
        timeout = detect_timeout()

        max_retries = 4
        for attempt in range(max_retries):
            start = time.perf_counter()
            try:
                async with httpx.AsyncClient(timeout=timeout) as client:
                    r = await client.post(url, headers=headers, json=payload)
            except httpx.RequestError as e:
                if attempt == max_retries - 1:
                    return ApiCallResult(text=f"(network error: {e!r})", infra_error=True)
                await asyncio.sleep(2**attempt + random.random())
                continue

            elapsed = time.perf_counter() - start
            if r.status_code in (429, 500, 502, 503, 504) and attempt < max_retries - 1:
                # OpenRouter / provider rate-limit or transient overload
                await asyncio.sleep(2**attempt + random.random())
                continue
            if r.status_code >= 400:
                return ApiCallResult(
                    text=f"(API {r.status_code}: {r.text[:400]})",
                    latency_s=elapsed,
                    effective_model=model,
                    infra_error=True,
                )

            # OpenRouter streams whitespace keep-alive padding during slow
            # generations (e.g. deepseek-v4-pro + reasoning). Intermittently a
            # 200 comes back as padding-ONLY with no JSON envelope → r.json()
            # raises and, unguarded, kills the whole run (recorded as nothing).
            # Treat an unparseable / empty / choices-less body as transient and
            # retry; only give up after the last attempt.
            try:
                data = r.json()
            except ValueError:
                data = None
            if not isinstance(data, dict) or not data.get("choices"):
                if attempt < max_retries - 1:
                    await asyncio.sleep(2**attempt + random.random())
                    continue
                return ApiCallResult(
                    text="(empty/unparseable OpenRouter body after retries)",
                    latency_s=elapsed,
                    effective_model=model,
                    infra_error=True,
                )
            text = self._extract_text(data)
            usage = data.get("usage", {}) or {}
            ctd = usage.get("completion_tokens_details") or {}
            ptd = usage.get("prompt_tokens_details") or {}
            # OpenRouter returns the resolved upstream id in `model` (e.g.
            # we ask for "openai/gpt-oss-120b:free" and the response says
            # "openai/gpt-oss-120b" — substring-matched as a non-mismatch
            # by the C10 check).
            served = data.get("model") or None
            return ApiCallResult(
                text=text,
                input_tokens=int(usage.get("prompt_tokens", 0)),
                output_tokens=int(usage.get("completion_tokens", 0)),
                # Same schema as the exploit adapter — verified live
                # against nvidia/arcee/liquid free reasoning models.
                reasoning_tokens=int(ctd.get("reasoning_tokens", 0) or 0),
                cached_tokens=int(ptd.get("cached_tokens", 0) or 0),
                cost_usd=0.0,  # free tier
                latency_s=elapsed,
                raw_response=data,
                effective_model=model,
                served_model=served,
            )

        return ApiCallResult(
            text="(rate-limited; retries exhausted)", effective_model=model, infra_error=True
        )

    @staticmethod
    def _extract_text(data: dict[str, Any]) -> str:
        choices = data.get("choices") or []
        if not choices:
            return ""
        msg = choices[0].get("message") or {}
        return str(msg.get("content") or "")
