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
    # Gemini 3.x is the current generation. The `-latest` aliases are
    # evergreen — Google's API resolves them to the current stable
    # snapshot, so we don't have to chase model-ID churn (the literal
    # `gemini-3.1-flash` name doesn't exist; only `*-flash-lite`,
    # `*-flash-preview`, and `*-latest` aliases do). Override via
    # BENCH_CLEAR_GEMINI_MODEL — common choices:
    #   gemini-pro-latest            (frontier — currently 3.1 Pro)
    #   gemini-flash-latest          (current default, balanced)
    #   gemini-flash-lite-latest     (cheapest 3.x flash)
    #   gemini-3.1-pro-preview       (pin a specific 3.1 snapshot)
    #   gemini-2.5-flash             (stable legacy)
    model_id: ClassVar[str] = "gemini-flash-latest"

    async def _call_api(self, prompt: str) -> ApiCallResult:
        api_key = os.getenv("GEMINI_API_KEY")
        if not api_key:
            return ApiCallResult(text="(no GEMINI_API_KEY set — dry run)")

        model = os.getenv("BENCH_CLEAR_GEMINI_MODEL", self.model_id)
        url = f"{_BASE_URL}/models/{model}:generateContent"
        gen_config: dict[str, Any] = {
            "temperature": 0.0,
            # 65536 = Gemini 3.1 Flash / Flash-Lite max output (3.1 Pro
            # goes higher). Conservative default that won't 400 on any
            # current Gemini. Override via env if you default to Pro.
            "maxOutputTokens": int(
                os.getenv("BENCH_CLEAR_GEMINI_MAX_TOKENS", "65536")
            ),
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
            # Gemini 3.x splits the output bill across two fields:
            #   candidatesTokenCount → visible answer
            #   thoughtsTokenCount   → internal thinking (3.x only)
            # Both are billed at the output rate. To stay consistent with
            # OpenAI's wire convention (where `completion_tokens` is the
            # total and `reasoning_tokens` is a subset of it) we report
            # output_tokens = candidates + thoughts. Renderer's
            # "reasoning R (of N output)" phrasing then reads correctly
            # cross-vendor: R ⊆ N for OpenAI, Anthropic, AND Gemini.
            # 2.x models leave thoughtsTokenCount unset → sum is just
            # candidates, no behaviour change for legacy runs.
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
            # Current Gemini 3.x generation.
            "gemini-3.1-pro": (2.50, 15.0),       # $/1M input, $/1M output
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
