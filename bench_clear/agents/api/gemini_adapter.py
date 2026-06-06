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

from bench_clear.agents.api.base import (
    ApiCallResult,
    BaseDetectApiAgent,
    detect_timeout,
)
from bench_clear.core.agent import agent_registry

_BASE_URL = "https://generativelanguage.googleapis.com/v1beta"


@agent_registry.register
class GeminiDetectAgent(BaseDetectApiAgent):
    name: ClassVar[str] = "gemini-detect"
    # `-latest` aliases track Google's current stable snapshot (avoids
    # model-ID churn). Override via BENCH_CLEAR_GEMINI_MODEL, e.g.
    # gemini-pro-latest / gemini-flash-lite-latest / gemini-2.5-flash.
    model_id: ClassVar[str] = "gemini-flash-latest"

    def _openrouter_model(self) -> str:
        """OpenRouter model id for the no-GEMINI-key fallback. A
        `BENCH_CLEAR_GEMINI_MODEL` that looks like an OpenRouter id (contains
        '/') wins; else `BENCH_CLEAR_GEMINI_OPENROUTER_MODEL` (default Flash)."""
        m = os.getenv("BENCH_CLEAR_GEMINI_MODEL", "").strip()
        if "/" in m:
            return m
        return os.getenv("BENCH_CLEAR_GEMINI_OPENROUTER_MODEL", "google/gemini-3.5-flash")

    async def _call_api(self, prompt: str) -> ApiCallResult:
        # Routing policy: the gemini API adapter runs on OpenRouter; native Gemini
        # only when BENCH_CLEAR_GEMINI_FORCE_NATIVE=1. So a stray GEMINI_API_KEY in
        # the env no longer reroutes Gemini to native. Reasoning effort flows via
        # BENCH_CLEAR_OPENROUTER_REASONING_EFFORT.
        if os.getenv("BENCH_CLEAR_GEMINI_FORCE_NATIVE") != "1" and os.getenv("OPENROUTER_API_KEY"):
            from bench_clear.agents.api.openrouter_adapter import OpenRouterDetectAgent

            d = OpenRouterDetectAgent()
            d._model_override = self._openrouter_model()
            return await d._call_api(prompt)

        api_key = os.getenv("GEMINI_API_KEY")
        if not api_key:
            return ApiCallResult(
                text="(no OPENROUTER_API_KEY and no GEMINI_API_KEY — dry run)",
                infra_error=True,
            )

        model = os.getenv("BENCH_CLEAR_GEMINI_MODEL", self.model_id)
        url = f"{_BASE_URL}/models/{model}:generateContent"
        gen_config: dict[str, Any] = {
            "temperature": 0.0,
            # 65536 = Gemini 3.1 Flash / Flash-Lite max output (3.1 Pro
            # goes higher). Conservative default that won't 400 on any
            # current Gemini. Override via env if you default to Pro.
            "maxOutputTokens": int(os.getenv("BENCH_CLEAR_GEMINI_MAX_TOKENS", "65536")),
        }
        # Gemini 3.x thinking: thinkingConfig nests under generationConfig.
        # Valid thinkingLevel values: minimal | low | medium | high.
        # Defaults: 3.1 Flash/Flash-Lite → minimal; 3.1 Pro → high (and Pro
        # cannot be turned off). 2.x ignores thinkingConfig silently.
        thinking_level = os.getenv("BENCH_CLEAR_GEMINI_THINKING_LEVEL")
        if thinking_level:
            gen_config["thinkingConfig"] = {"thinkingLevel": thinking_level}
        payload: dict[str, Any] = {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": gen_config,
        }
        params = {"key": api_key}
        # httpx auto-uses HTTPS_PROXY when present — that's the squid sidecar
        # in blocked mode. We do NOT explicitly trust env here; httpx does.
        timeout = detect_timeout()

        max_retries = 4
        for attempt in range(max_retries):
            start = time.perf_counter()
            try:
                async with httpx.AsyncClient(timeout=timeout) as client:
                    r = await client.post(url, params=params, json=payload)
            except httpx.RequestError as e:
                if attempt == max_retries - 1:
                    return ApiCallResult(text=f"(network error: {e!r})", infra_error=True)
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
                    infra_error=True,
                )

            data = r.json()
            text = self._extract_text(data)
            usage = data.get("usageMetadata", {}) or {}
            # Gemini 3.x splits the output bill across two fields:
            #   candidatesTokenCount → visible answer
            #   thoughtsTokenCount   → internal thinking (3.x only)
            # Both billed at the output rate. Report output = candidates +
            # thoughts so reasoning ⊆ output matches the OpenAI/Anthropic
            # convention. 2.x leaves thoughts unset (sum = candidates).
            visible_out = int(usage.get("candidatesTokenCount", 0))
            thoughts = int(usage.get("thoughtsTokenCount", 0) or 0)
            total_out = visible_out + thoughts
            # Cost: rebuild usage with the merged total so the per-token
            # estimator bills thoughts as output (which is how Google
            # actually invoices). Pass thoughts explicitly so vendors
            # that price reasoning differently (none today, but future-
            # proof) can override.
            billable_usage = {
                **usage,
                "candidatesTokenCount": total_out,
            }
            cost = self._estimate_cost_usd(model, billable_usage)
            # Gemini v1beta returns `modelVersion` (e.g. "gemini-3.1-flash-
            # 001") when an alias like `gemini-flash-latest` was requested.
            # `model` is sometimes also present on the response envelope —
            # fall back to it for forward-compat.
            served = data.get("modelVersion") or data.get("model") or None
            return ApiCallResult(
                text=text,
                input_tokens=int(usage.get("promptTokenCount", 0)),
                output_tokens=total_out,
                reasoning_tokens=thoughts,
                cached_tokens=int(usage.get("cachedContentTokenCount", 0) or 0),
                cost_usd=cost,
                latency_s=elapsed,
                raw_response=data,
                effective_model=model,
                served_model=served,
            )

        return ApiCallResult(text="(rate-limited; retries exhausted)", infra_error=True)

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
            # Current Gemini 3.x generation.
            "gemini-3.1-pro": (2.50, 15.0),  # $/1M input, $/1M output
            "gemini-3.1-flash": (0.40, 3.50),
            "gemini-3.1-flash-lite": (0.10, 0.50),
            # Legacy 2.x — still supported, still has pricing.
            "gemini-2.5-pro": (1.25, 10.0),
            "gemini-2.5-flash": (0.30, 2.50),
            "gemini-2.0-flash": (0.10, 0.40),
        }
        per_in, per_out = pricing.get(model, (0.0, 0.0))
        inp = int(usage.get("promptTokenCount", 0))
        out = int(usage.get("candidatesTokenCount", 0))
        return (inp / 1_000_000) * per_in + (out / 1_000_000) * per_out
