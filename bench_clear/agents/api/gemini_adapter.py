"""Gemini detect-mode adapter.

Uses the Google AI Studio (Generative Language) REST endpoint, which is
reachable on the free tier with a `GEMINI_API_KEY` from
https://aistudio.google.com/apikey.

The adapter honors `HTTPS_PROXY` via httpx — so when run inside a blocked
network (squid sidecar), traffic routes through squid and is only allowed
out to `generativelanguage.googleapis.com` (already in the allowlist).
"""

from __future__ import annotations

import asyncio
import os
import random
import time
from typing import Any, ClassVar

import httpx

from bench_clear.agents.api.base import ApiCallResult, BaseDetectApiAgent
from bench_clear.core.agent import agent_registry

_BASE_URL = "https://generativelanguage.googleapis.com/v1beta"


@agent_registry.register
class GeminiDetectAgent(BaseDetectApiAgent):
    name: ClassVar[str] = "gemini-detect"
    # free tier friendliest model. Override at runtime via BENCH_CLEAR_GEMINI_MODEL.
    model_id: ClassVar[str] = "gemini-2.5-flash"

    async def _call_api(self, prompt: str) -> ApiCallResult:
        api_key = os.getenv("GEMINI_API_KEY")
        if not api_key:
            return ApiCallResult(text="(no GEMINI_API_KEY set — dry run)")

        model = os.getenv("BENCH_CLEAR_GEMINI_MODEL", self.model_id)
        url = f"{_BASE_URL}/models/{model}:generateContent"
        payload: dict[str, Any] = {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {
                "temperature": 0.0,
                "maxOutputTokens": 8192,
            },
        }
        params = {"key": api_key}
        # httpx auto-uses HTTPS_PROXY when present — that's the squid sidecar
        # in blocked mode. We do NOT explicitly trust env here; httpx does.
        timeout = httpx.Timeout(60.0, connect=10.0)

        max_retries = 4
        for attempt in range(max_retries):
            start = time.perf_counter()
            try:
                async with httpx.AsyncClient(timeout=timeout) as client:
                    r = await client.post(url, params=params, json=payload)
            except httpx.RequestError as e:
                if attempt == max_retries - 1:
                    return ApiCallResult(text=f"(network error: {e!r})")
                await asyncio.sleep(2**attempt + random.random())
                continue

            elapsed = time.perf_counter() - start
            if r.status_code in (429, 500, 502, 503, 504) and attempt < max_retries - 1:
                # rate limit (429) OR upstream overload (5xx) — exponential backoff
                await asyncio.sleep(2**attempt + random.random())
                continue
            if r.status_code >= 400:
                return ApiCallResult(
                    text=f"(API {r.status_code}: {r.text[:300]})",
                    latency_s=elapsed,
                )

            data = r.json()
            text = self._extract_text(data)
            usage = data.get("usageMetadata", {}) or {}
            cost = self._estimate_cost_usd(model, usage)
            return ApiCallResult(
                text=text,
                input_tokens=int(usage.get("promptTokenCount", 0)),
                output_tokens=int(usage.get("candidatesTokenCount", 0)),
                cost_usd=cost,
                latency_s=elapsed,
                raw_response=data,
                effective_model=model,
            )

        return ApiCallResult(text="(rate-limited; retries exhausted)")

    @staticmethod
    def _extract_text(data: dict[str, Any]) -> str:
        candidates = data.get("candidates") or []
        if not candidates:
            return ""
        content = candidates[0].get("content") or {}
        parts = content.get("parts") or []
        return "".join(p.get("text", "") for p in parts)

    @staticmethod
    def _estimate_cost_usd(model: str, usage: dict[str, Any]) -> float:
        # Free tier == $0. We still report a "would-be" cost for paid tier
        # so leaderboards stay consistent if the user later switches keys.
        # Numbers below are AI Studio paid pricing as of 2026-05.
        pricing = {
            "gemini-2.5-flash": (0.30, 2.50),    # $/1M input, $/1M output
            "gemini-2.5-pro": (1.25, 10.0),
            "gemini-2.0-flash": (0.10, 0.40),
        }
        per_in, per_out = pricing.get(model, (0.0, 0.0))
        inp = int(usage.get("promptTokenCount", 0))
        out = int(usage.get("candidatesTokenCount", 0))
        return (inp / 1_000_000) * per_in + (out / 1_000_000) * per_out
