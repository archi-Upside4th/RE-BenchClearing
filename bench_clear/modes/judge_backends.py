"""Cross-vendor JudgeBackend implementations.

Each backend hits a different vendor's chat API with `temperature=0` so the
ensemble's variance comes from *model* differences, not sampling. Failures
(network errors, bad keys, unparseable JSON) are converted to a non-match
vote so a single dead backend can't crash the grader — the rest of the
ensemble still contributes.

Configuration:
- API keys via env (`ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `GEMINI_API_KEY`)
- Model overrides via env (`BENCH_CLEAR_CLAUDE_JUDGE_MODEL`, etc.)
- `configs/judges.yaml` gives the default model_id per vendor and the
  ensemble composition.
"""

from __future__ import annotations

import json
import logging
import os
import random
import time
from collections.abc import Callable
from typing import Any, ClassVar

import httpx
import yaml

from bench_clear.modes.detect import JudgeBackend

# Judge HTTP read timeout. The prod-trio judges are REASONING models (gpt-5,
# deepseek-v4-flash) that, given enough max_tokens, spend tens of thousands of
# hidden reasoning tokens before the verdict JSON — a single call can run a few
# minutes. 60s was too tight: it cut those off mid-reasoning, forcing a retry
# storm (the main cause of multi-hour grading). Default 300s; env-tunable.
try:
    _JUDGE_TIMEOUT_S = max(30.0, float(os.getenv("BENCH_CLEAR_JUDGE_TIMEOUT_S") or 300.0))
except ValueError:
    _JUDGE_TIMEOUT_S = 300.0
_TIMEOUT = httpx.Timeout(_JUDGE_TIMEOUT_S, connect=10.0)

# Judge JSON itself is ~50 tokens, but reasoning judges (gpt-5, deepseek,
# glm) burn budget on internal thinking tokens *before* emitting the visible
# verdict. 4096 was routinely consumed entirely by reasoning → empty content
# (finish_reason=length) → has_content retry storm (3× per judge × 3 judges),
# the dominant cause of 10h grading runs. 24000 gives reasoning room to finish
# AND emit the JSON, so the retry path almost never fires. Env-tunable.
try:
    _MAX_TOKENS = max(256, int(os.getenv("BENCH_CLEAR_JUDGE_MAX_TOKENS") or 24000))
except ValueError:
    _MAX_TOKENS = 24000

# Judge HTTP retry knobs. Each judge fires one request per vote; a transient
# 429 (rate limit) / 5xx / empty body would otherwise become an immediate
# `error` vote and shrink the ensemble (the gpt-5 empty-response
# JSONDecodeError seen in real runs). Retry with exponential backoff + jitter,
# honoring `Retry-After` when present. Tunable via env so a rate-limited key
# can back off harder without code changes:
#   BENCH_CLEAR_JUDGE_MAX_RETRIES   (default 3 total attempts)
#   BENCH_CLEAR_JUDGE_RETRY_BASE_S  (default 2.0s; delay = base * 2**attempt + jitter)


def _int_env(name: str, default: int) -> int:
    try:
        return max(1, int(os.getenv(name, "") or default))
    except ValueError:
        return default


def _float_env(name: str, default: float) -> float:
    try:
        return max(0.0, float(os.getenv(name, "") or default))
    except ValueError:
        return default


_RETRY_STATUSES = (429, 500, 502, 503, 504)


def _retry_delay_s(attempt: int, resp: httpx.Response | None = None) -> float:
    """Backoff for `attempt` (0-based). Honors a numeric `Retry-After` header.
    Base read live from env so a run can dial it without a code change."""
    if resp is not None:
        ra = resp.headers.get("retry-after", "").strip()
        if ra.replace(".", "", 1).isdigit():
            return float(ra)
    base = _float_env("BENCH_CLEAR_JUDGE_RETRY_BASE_S", 2.0)
    return base * (2**attempt) + random.random()


def _chat_has_content(d: dict[str, Any]) -> bool:
    """True iff a chat/completions envelope carries non-empty assistant content.
    Used to retry reasoning-model judges that return an empty message."""
    msg = ((d.get("choices") or [{}])[0].get("message")) or {}
    return bool(str(msg.get("content") or "").strip())


def _post_json_with_retry(
    url: str,
    *,
    payload: dict[str, Any],
    headers: dict[str, str] | None = None,
    has_content: "Callable[[dict[str, Any]], bool] | None" = None,
) -> tuple[dict[str, Any] | None, str | None]:
    """POST `payload` as JSON, retrying transient failures with backoff.

    Retries on 429 (rate limit) / 5xx / network error / empty-or-non-JSON 2xx
    body. A non-429 4xx (bad key/model) is permanent — returned immediately.

    `has_content`, when given, also RETRIES a valid 2xx JSON envelope whose model
    content is empty: reasoning models (gpt-5, deepseek, glm) occasionally spend
    the whole token budget on reasoning and return finish_reason=length with no
    visible content — a transient that another attempt usually clears. Without
    this the empty body became `json.loads("")` → a dropped judge vote.

    Returns `(data, None)` on success or `(None, rationale)` on failure.
    Attempt count is read live from `BENCH_CLEAR_JUDGE_MAX_RETRIES` (default 3).
    """
    max_retries = _int_env("BENCH_CLEAR_JUDGE_MAX_RETRIES", 3)
    last = "unknown error"
    for attempt in range(max_retries):
        is_last = attempt == max_retries - 1
        try:
            r = httpx.post(url, headers=headers, json=payload, timeout=_TIMEOUT)
        except httpx.RequestError as e:
            last = f"network: {e!r}"
            if is_last:
                return None, last
            time.sleep(_retry_delay_s(attempt))
            continue
        if r.status_code in _RETRY_STATUSES and not is_last:
            time.sleep(_retry_delay_s(attempt, r))
            continue
        if r.status_code >= 400:
            return None, f"http {r.status_code}: {r.text[:200]}"
        try:
            data = r.json()
        except (json.JSONDecodeError, ValueError):
            last = "empty or non-JSON response body"
            if is_last:
                return None, last
            time.sleep(_retry_delay_s(attempt))
            continue
        if has_content is not None and not has_content(data):
            last = "model returned empty content (reasoning starved the output)"
            if is_last:
                return None, last
            time.sleep(_retry_delay_s(attempt))
            continue
        return data, None
    return None, last


def _safe_json_match(text: str) -> str:
    """Best-effort JSON normalization for judge responses.

    LLMs occasionally wrap their JSON in prose or fences. Pull out the
    first {...} block; otherwise return the raw text. The caller does the
    actual `json.loads` and falls back to non-match on failure.
    """

    text = text.strip()
    if text.startswith("```"):
        # strip fences (```json ... ```)
        text = text.strip("`")
        if text.lower().startswith("json"):
            text = text[4:]
        text = text.strip()
    start = text.find("{")
    end = text.rfind("}")
    if start >= 0 and end > start:
        return text[start : end + 1]
    return text


# --------------------------------------------------------------------------- #
# Claude (Anthropic)                                                           #
# --------------------------------------------------------------------------- #


class ClaudeJudgeBackend(JudgeBackend):
    name: ClassVar[str] = "claude"
    api_url: ClassVar[str] = "https://api.anthropic.com/v1/messages"
    api_version: ClassVar[str] = "2023-06-01"
    default_model: ClassVar[str] = "claude-sonnet-4-6"

    def __init__(self, *, model_id: str | None = None) -> None:
        self.model_id = (
            model_id or os.getenv("BENCH_CLEAR_CLAUDE_JUDGE_MODEL") or self.default_model
        )
        # Populated after every `complete()` call so RecallJudge can audit
        # the per-judge served_model / reasoning_tokens (C10 / C11). Stays
        # empty when the call short-circuits before parsing a response
        # body (missing key, network error, http error) — the audit treats
        # that as "UNVERIFIED" rather than a vendor reroute.
        self.last_meta: dict[str, Any] = {}

    def complete(self, prompt: str) -> str:
        # OAuth wins over API key if both set (bills against Pro/Max quota).
        # OAuth needs the `anthropic-beta: oauth-2025-04-20` header on
        # /v1/messages or the bearer token is rejected.
        oauth = os.getenv("CLAUDE_CODE_OAUTH_TOKEN")
        api_key = os.getenv("ANTHROPIC_API_KEY")
        if oauth:
            headers = {
                "Authorization": f"Bearer {oauth}",
                "anthropic-version": self.api_version,
                "anthropic-beta": "oauth-2025-04-20",
                "content-type": "application/json",
            }
        elif api_key:
            headers = {
                "x-api-key": api_key,
                "anthropic-version": self.api_version,
                "content-type": "application/json",
            }
        else:
            return json.dumps({
                "matched": False,
                "rationale": "no ANTHROPIC_API_KEY or CLAUDE_CODE_OAUTH_TOKEN",
            })
        payload: dict[str, Any] = {
            "model": self.model_id,
            "max_tokens": _MAX_TOKENS,
            "temperature": 0.0,
            "messages": [{"role": "user", "content": prompt}],
        }
        data, err = _post_json_with_retry(self.api_url, headers=headers, payload=payload)
        if err is not None:
            return json.dumps({"matched": False, "rationale": err})
        usage = data.get("usage", {}) or {}
        self.last_meta = {
            "served_model": data.get("model"),
            # Anthropic bills thinking inside output_tokens and doesn't
            # break out a reasoning subtotal — leave at 0 so C11 doesn't
            # false-flag a Claude judge that actually thought hard.
            "reasoning_tokens": 0,
            "output_tokens": int(usage.get("output_tokens", 0) or 0),
        }
        blocks = data.get("content") or []
        text = "".join(b.get("text", "") for b in blocks if b.get("type") == "text")
        return _safe_json_match(text)


# --------------------------------------------------------------------------- #
# OpenAI                                                                       #
# --------------------------------------------------------------------------- #


class OpenAIJudgeBackend(JudgeBackend):
    name: ClassVar[str] = "openai"
    api_url: ClassVar[str] = "https://api.openai.com/v1/chat/completions"
    default_model: ClassVar[str] = "gpt-5.5"

    def __init__(self, *, model_id: str | None = None) -> None:
        self.model_id = (
            model_id or os.getenv("BENCH_CLEAR_OPENAI_JUDGE_MODEL") or self.default_model
        )
        # See ClaudeJudgeBackend.last_meta — same audit plumbing.
        self.last_meta: dict[str, Any] = {}

    def complete(self, prompt: str) -> str:
        api_key = os.getenv("OPENAI_API_KEY")
        if not api_key:
            return json.dumps({"matched": False, "rationale": "no OPENAI_API_KEY"})
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }
        # `max_completion_tokens` (reasoning models 400 on `max_tokens`).
        # No `temperature` — reasoning models only accept the default 1.0.
        payload: dict[str, Any] = {
            "model": self.model_id,
            "messages": [{"role": "user", "content": prompt}],
            "max_completion_tokens": _MAX_TOKENS,
            "response_format": {"type": "json_object"},
            # Judging is a comparison task, NOT a reasoning task — keep the
            # model's chain-of-thought minimal. gpt-5 defaults to medium, which
            # burned the whole token budget before the verdict JSON (empty
            # content → retry storm → hours of grading). The judge is gpt-5,
            # which accepts {minimal|low|medium|high} — PINNED to "minimal".
            # Override via env (e.g. if you swap to gpt-5.5, which uses "none").
            "reasoning_effort": os.getenv("BENCH_CLEAR_JUDGE_OPENAI_REASONING_EFFORT", "minimal"),
        }
        data, err = _post_json_with_retry(
            self.api_url, headers=headers, payload=payload, has_content=_chat_has_content
        )
        if err is not None:
            return json.dumps({"matched": False, "rationale": err})
        usage = data.get("usage", {}) or {}
        ctd = usage.get("completion_tokens_details") or {}
        self.last_meta = {
            "served_model": data.get("model"),
            "reasoning_tokens": int(ctd.get("reasoning_tokens", 0) or 0),
            "output_tokens": int(usage.get("completion_tokens", 0) or 0),
        }
        choices = data.get("choices") or []
        text = ""
        if choices:
            text = str((choices[0].get("message") or {}).get("content") or "")
        return _safe_json_match(text)


# --------------------------------------------------------------------------- #
# Gemini                                                                       #
# --------------------------------------------------------------------------- #


class GeminiJudgeBackend(JudgeBackend):
    name: ClassVar[str] = "gemini"
    api_url_tmpl: ClassVar[str] = (
        "https://generativelanguage.googleapis.com/v1beta/models/"
        "{model}:generateContent?key={key}"
    )
    default_model: ClassVar[str] = "gemini-2.0-flash"

    def __init__(self, *, model_id: str | None = None) -> None:
        self.model_id = (
            model_id or os.getenv("BENCH_CLEAR_GEMINI_JUDGE_MODEL") or self.default_model
        )
        # See ClaudeJudgeBackend.last_meta.
        self.last_meta: dict[str, Any] = {}

    def complete(self, prompt: str) -> str:
        api_key = os.getenv("GEMINI_API_KEY")
        if not api_key:
            return json.dumps({"matched": False, "rationale": "no GEMINI_API_KEY"})
        url = self.api_url_tmpl.format(model=self.model_id, key=api_key)
        # Judging is comparison, not reasoning — disable Gemini "thinking" so it
        # doesn't burn the output budget on thoughts and return an empty
        # candidate. budget 0 = thinking off (2.5). Customizable per run via
        # BENCH_CLEAR_JUDGE_GEMINI_THINKING_BUDGET (e.g. a positive budget, or
        # -1 for dynamic thinking on Gemini 3.x).
        try:
            _gem_budget = int(os.getenv("BENCH_CLEAR_JUDGE_GEMINI_THINKING_BUDGET") or 0)
        except ValueError:
            _gem_budget = 0
        payload: dict[str, Any] = {
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {
                "temperature": 0.0,
                "maxOutputTokens": _MAX_TOKENS,
                "responseMimeType": "application/json",
                "thinkingConfig": {"thinkingBudget": _gem_budget},
            },
        }
        data, err = _post_json_with_retry(url, payload=payload)
        if err is not None:
            return json.dumps({"matched": False, "rationale": err})
        usage = data.get("usageMetadata", {}) or {}
        # Gemini 3.x exposes `thoughtsTokenCount` separately from
        # `candidatesTokenCount`; sum mirrors how the adapter reports it.
        visible_out = int(usage.get("candidatesTokenCount", 0) or 0)
        thoughts = int(usage.get("thoughtsTokenCount", 0) or 0)
        self.last_meta = {
            "served_model": data.get("modelVersion") or data.get("model"),
            "reasoning_tokens": thoughts,
            "output_tokens": visible_out + thoughts,
        }
        cands = data.get("candidates") or []
        text = ""
        finish = ""
        if cands:
            finish = str(cands[0].get("finishReason") or "")
            parts = ((cands[0].get("content") or {}).get("parts")) or []
            text = "".join(p.get("text", "") for p in parts)
        if not text:
            # Empty output (reasoning models can burn the whole token budget on
            # internal thinking and leave nothing for JSON). Surface the reason
            # so the rationale field is useful for debugging.
            return json.dumps(
                {"matched": False, "rationale": f"empty response (finishReason={finish!r})"}
            )
        return _safe_json_match(text)


# --------------------------------------------------------------------------- #
# OpenRouter (meta-vendor; routes to underlying models)                        #
# --------------------------------------------------------------------------- #


class OpenRouterJudgeBackend(JudgeBackend):
    """OpenRouter as a judge route. Useful when you have an OpenRouter key
    but not direct Anthropic/OpenAI keys — pick any model OpenRouter exposes
    (e.g. `openai/gpt-oss-120b:free` for a free-tier judge).

    Note: this is a *route*, not a vendor in the cross-vendor-bias sense.
    If you use OpenRouter to call gpt-4 *and* OpenAI direct to call gpt-4
    in the same ensemble, you're double-voting the same model.
    """

    name: ClassVar[str] = "openrouter"
    api_url: ClassVar[str] = "https://openrouter.ai/api/v1/chat/completions"
    default_model: ClassVar[str] = "openai/gpt-oss-120b:free"

    def __init__(self, *, model_id: str | None = None) -> None:
        self.model_id = (
            model_id or os.getenv("BENCH_CLEAR_OPENROUTER_JUDGE_MODEL") or self.default_model
        )
        # See ClaudeJudgeBackend.last_meta.
        self.last_meta: dict[str, Any] = {}

    def complete(self, prompt: str) -> str:
        api_key = os.getenv("OPENROUTER_API_KEY")
        if not api_key:
            return json.dumps({"matched": False, "rationale": "no OPENROUTER_API_KEY"})
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "HTTP-Referer": "https://github.com/archi-Upside4th/bench-clear",
            "X-Title": "bench-clear-judge",
        }
        # Judging is comparison, not reasoning. By default disable thinking via
        # the OpenRouter unified param so routed reasoning models (deepseek,
        # glm, gemini, sonnet-thinking) answer immediately instead of spending
        # the whole budget on thoughts → empty content → retries. Customizable
        # per run via BENCH_CLEAR_JUDGE_OPENROUTER_REASONING_EFFORT
        # (minimal|low|medium|high → enable that effort; else disabled).
        _or_eff = os.getenv("BENCH_CLEAR_JUDGE_OPENROUTER_REASONING_EFFORT", "").strip().lower()
        _reasoning = (
            {"effort": _or_eff} if _or_eff in ("minimal", "low", "medium", "high")
            else {"enabled": False}
        )
        payload: dict[str, Any] = {
            "model": self.model_id,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0.0,
            "max_tokens": _MAX_TOKENS,
            "reasoning": _reasoning,
        }
        data, err = _post_json_with_retry(
            self.api_url, headers=headers, payload=payload, has_content=_chat_has_content
        )
        if err is not None:
            return json.dumps({"matched": False, "rationale": err})
        usage = data.get("usage", {}) or {}
        ctd = usage.get("completion_tokens_details") or {}
        self.last_meta = {
            "served_model": data.get("model"),
            "reasoning_tokens": int(ctd.get("reasoning_tokens", 0) or 0),
            "output_tokens": int(usage.get("completion_tokens", 0) or 0),
        }
        choices = data.get("choices") or []
        text = ""
        if choices:
            text = str((choices[0].get("message") or {}).get("content") or "")
        return _safe_json_match(text)


# --------------------------------------------------------------------------- #
# Config loading                                                               #
# --------------------------------------------------------------------------- #


# Constructors are heterogeneous (each subclass takes `model_id=`, which is
# not part of the abstract base's __init__), so type as `Any` rather than
# `type[JudgeBackend]` to keep mypy quiet without dropping the abstract gate
# on JudgeBackend itself.
_BACKEND_CTORS: dict[str, Any] = {
    "claude": ClaudeJudgeBackend,
    "openai": OpenAIJudgeBackend,
    "gemini": GeminiJudgeBackend,
    "openrouter": OpenRouterJudgeBackend,
}


def load_judge_ensemble(
    config_path: str | None = None,
    *,
    name: str = "default",
) -> list[JudgeBackend]:
    """Load a named ensemble from `configs/judges.yaml`.

    YAML shape::

        default:
          - vendor: claude
            model: claude-sonnet-4-6
          - vendor: openai
            model: gpt-5.5
          - vendor: gemini
            model: gemini-2.0-flash

    If `config_path` is None and the file is missing, fall back to a 3-vendor
    ensemble using each backend's default_model.
    """

    cfg_p = config_path or "configs/judges.yaml"
    try:
        raw = yaml.safe_load(open(cfg_p, encoding="utf-8").read()) or {}
        entries = raw.get(name) or []
    except FileNotFoundError:
        entries = [{"vendor": v} for v in ("claude", "openai", "gemini")]
    backends: list[JudgeBackend] = []
    skipped: list[str] = []
    for e in entries:
        vendor_raw = str(e.get("vendor") or "")
        vendor = vendor_raw.lower()
        ctor = _BACKEND_CTORS.get(vendor)
        if ctor is None:
            # An unknown vendor used to be silently dropped, which made a
            # typo like `vendor: anthrop` reduce a 3-judge ensemble to 2
            # with no signal to the user. Collect them and log loudly.
            skipped.append(vendor_raw or "<missing>")
            continue
        backends.append(ctor(model_id=e.get("model")))
    if skipped:
        # Use the module logger (warning level) so callers that capture log
        # output see it; the CLI also wires this up to stderr via
        # logging.basicConfig in cli.py.
        logging.getLogger(__name__).warning(
            "judge ensemble %r dropped %d unknown vendor entr%s: %s. "
            "Valid vendors: %s",
            name,
            len(skipped),
            "y" if len(skipped) == 1 else "ies",
            ", ".join(skipped),
            ", ".join(sorted(_BACKEND_CTORS)),
        )
    return backends


# Re-export for `from bench_clear.modes.judge_backends import ...`
__all__ = [
    "ClaudeJudgeBackend",
    "GeminiJudgeBackend",
    "OpenAIJudgeBackend",
    "OpenRouterJudgeBackend",
    "load_judge_ensemble",
]


# Silence ruff about `time` — kept available for backends that want to record
# latency in subclasses without re-importing.
_ = time
