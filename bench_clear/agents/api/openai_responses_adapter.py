"""OpenAI Responses-API detect-mode adapter.

Targets `POST /v1/responses` instead of `/v1/chat/completions`. Required
for Responses-only models — currently `gpt-5-codex` (returns 404 on
chat-completions with: "This model is only supported in v1/responses").

Uses the synchronous HTTP variant (default when `stream` is omitted), not
the WSS streaming endpoint the codex CLI tool uses. We hit the exact
same model from the exact same vendor without any of the WSS
connection-disconnect issues the CLI surfaces.

Codex-specific quirks (live-verified, 2026-05):
  * `reasoning.effort` supports ONLY {low, medium, high}. Sending
    `minimal` or `xhigh` 400s with `unsupported_value` (other
    Responses-API models accept the wider set; chat-completions
    accepts {none, low, medium, high, xhigh}).
  * `temperature` is server-forced to 1.0 — sending any other value
    is silently ignored (or 400s on stricter snapshots). The adapter
    does not send it; `BENCH_CLEAR_OPENAI_TEMPERATURE` is a no-op
    here (it still works for openai-detect / openai-exploit).
  * `reasoning.summary` always comes back `null` — codex does not
    expose thinking traces. The `type: "reasoning"` item in `output`
    is therefore always content-less but still present, and the
    extractor must skip it (otherwise its empty summary contaminates
    the judge-facing raw on edge-case payloads).

Live-verified response shape (2026-05, `gpt-5-codex` snapshot):

    {
      "id": "resp_...", "object": "response", "status": "completed",
      "model": "gpt-5-codex",
      "output": [
        {"id": "rs_...", "type": "reasoning", "summary": []},  ← skip
        {"id": "msg_...", "type": "message", "role": "assistant",
         "content": [{"type": "output_text", "text": "...",
                      "annotations": [], "logprobs": []}]},     ← keep
      ],
      "usage": {
        "input_tokens": N,
        "output_tokens": M,  (includes reasoning_tokens)
        "output_tokens_details": {"reasoning_tokens": K},
        "input_tokens_details": {"cached_tokens": L},
        "total_tokens": N + M
      },
      "reasoning": {"effort": "medium"},
      "temperature": 1.0   (server-forced; can't override)
    }

Two non-obvious bits worth re-stating:

  1. `output` contains a `type: "reasoning"` item BEFORE the
     `type: "message"` item. The reasoning item's `summary` is
     usually empty but can be populated when reasoning_summary is
     requested. Concatenating both into `raw` would feed thinking
     traces into the judge — filter to `type == "message"`.

  2. `temperature` is server-forced to 1.0 for codex models. Sending
     a different value is silently ignored (or 400s on stricter
     snapshots). Don't even try.
"""

from __future__ import annotations

import asyncio
import hashlib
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

_API_URL = "https://api.openai.com/v1/responses"


@agent_registry.register
class OpenAIResponsesDetectAgent(BaseDetectApiAgent):
    name: ClassVar[str] = "openai-codex-detect"
    # gpt-5-codex is the Responses-only codex model. Override via
    # BENCH_CLEAR_OPENAI_MODEL — any future Responses-only OpenAI
    # model (e.g. another codex variant) routes through this same
    # adapter without code changes.
    model_id: ClassVar[str] = "gpt-5-codex"

    async def _call_api(self, prompt: str) -> ApiCallResult:
        api_key = os.getenv("OPENAI_API_KEY")
        if not api_key:
            return ApiCallResult(text="(no OPENAI_API_KEY set — dry run)")

        model = os.getenv("BENCH_CLEAR_OPENAI_MODEL", self.model_id)
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }
        payload: dict[str, Any] = {
            "model": model,
            # Responses API takes `input` as a plain string OR an array
            # of typed input items. Plain string works for single-turn
            # detect prompts.
            "input": prompt,
            # NB: this endpoint uses `max_output_tokens` (NOT
            # `max_completion_tokens` like chat-completions). 128k is
            # gpt-5-codex's max output cap; override via env if you run
            # a smaller-output variant or want cost control.
            "max_output_tokens": int(
                os.getenv("BENCH_CLEAR_OPENAI_MAX_TOKENS", "128000")
            ),
        }
        # reasoning_effort: gpt-5-codex defaults to "medium" server-side.
        # The Responses API takes this nested under `reasoning.effort`
        # (NOT top-level like chat-completions). For codex: accepted
        # values are {low, medium, high} only — `minimal` and `xhigh`
        # 400 with `unsupported_value`. Other Responses models may
        # accept the wider set; we pass-through whatever the user set
        # and let the API surface the error if it's rejected.
        effort = os.getenv("BENCH_CLEAR_OPENAI_REASONING_EFFORT")
        if effort:
            payload["reasoning"] = {"effort": effort}
        # prompt_cache_key: stable per-task identifier that lets the
        # Responses API serve the prompt prefix from cache on repeat
        # invocations (multi-judge ensemble, retries, batch reruns).
        # Cache hits surface as usage.input_tokens_details.cached_tokens
        # and are billed at a steep discount. Key is the SHA-256 of
        # the rendered prompt — same prompt → same key → cache hit,
        # different prompts → different keys (no false sharing).
        payload["prompt_cache_key"] = hashlib.sha256(
            prompt.encode("utf-8", errors="replace")
        ).hexdigest()[:32]
        # temperature is server-forced to 1.0 for codex — don't send.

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
                        text=f"(network error: {e!r})", effective_model=model
                    )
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
            # Surface any soft errors the API reports without 4xxing
            # (rare, but `error` is part of the schema).
            soft_err = data.get("error")
            if soft_err:
                return ApiCallResult(
                    text=f"(API soft error: {str(soft_err)[:400]})",
                    latency_s=elapsed,
                    effective_model=model,
                )

            text = self._extract_text(data)
            usage = data.get("usage", {}) or {}
            otd = usage.get("output_tokens_details") or {}
            itd = usage.get("input_tokens_details") or {}
            return ApiCallResult(
                text=text,
                input_tokens=int(usage.get("input_tokens", 0)),
                # `output_tokens` already includes reasoning_tokens —
                # this matches openai_adapter / claude_adapter /
                # gemini_adapter (post-merge), so show.py's
                # "reasoning R (of N output)" phrasing renders right.
                output_tokens=int(usage.get("output_tokens", 0)),
                reasoning_tokens=int(otd.get("reasoning_tokens", 0) or 0),
                cached_tokens=int(itd.get("cached_tokens", 0) or 0),
                latency_s=elapsed,
                raw_response=data,
                effective_model=model,
            )

        return ApiCallResult(
            text="(rate-limited; retries exhausted)", effective_model=model
        )

    @staticmethod
    def _extract_text(data: dict[str, Any]) -> str:
        """Pull the assistant message text out of the Responses-API envelope.

        The envelope is:
            output: [
              {type: "reasoning", id, summary: [...]},       ← skip
              {type: "message",   id, role: "assistant",
               content: [{type: "output_text", text: "..."},
                         {type: "output_text", text: "..."}]},
              ...
            ]

        Filter strictly to `type == "message"` items so reasoning
        traces (when populated) never leak into the audit report the
        judge ensemble grades. Concatenate every text chunk within a
        message's content; ignore non-text content types
        (annotations, logprobs) which carry no human-readable payload.
        """

        output = data.get("output") or []
        chunks: list[str] = []
        for item in output:
            if not isinstance(item, dict):
                continue
            if item.get("type") != "message":
                continue
            for c in item.get("content") or []:
                if not isinstance(c, dict):
                    continue
                if c.get("type") != "output_text":
                    continue
                t = c.get("text")
                if isinstance(t, str):
                    chunks.append(t)
        return "".join(chunks)
