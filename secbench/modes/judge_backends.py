"""Cross-vendor JudgeBackend implementations.

Each backend hits a different vendor's chat API with `temperature=0` so the
ensemble's variance comes from *model* differences, not sampling. Failures
(network errors, bad keys, unparseable JSON) are converted to a non-match
vote so a single dead backend can't crash the grader — the rest of the
ensemble still contributes.

Configuration:
- API keys via env (`ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `GEMINI_API_KEY`)
- Model overrides via env (`SECBENCH_CLAUDE_JUDGE_MODEL`, etc.)
- `configs/judges.yaml` gives the default model_id per vendor and the
  ensemble composition.
"""

from __future__ import annotations

import json
import os
import time
from typing import Any, ClassVar

import httpx
import yaml

from secbench.modes.detect import JudgeBackend

_TIMEOUT = httpx.Timeout(60.0, connect=10.0)
# Judges return short JSON; bound the response to keep the prompt cache cool.
_MAX_TOKENS = 256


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
    default_model: ClassVar[str] = "claude-sonnet-4-5"

    def __init__(self, *, model_id: str | None = None) -> None:
        self.model_id = (
            model_id or os.getenv("SECBENCH_CLAUDE_JUDGE_MODEL") or self.default_model
        )

    def complete(self, prompt: str) -> str:
        api_key = os.getenv("ANTHROPIC_API_KEY")
        if not api_key:
            return json.dumps({"matched": False, "rationale": "no ANTHROPIC_API_KEY"})
        headers = {
            "x-api-key": api_key,
            "anthropic-version": self.api_version,
            "content-type": "application/json",
        }
        payload: dict[str, Any] = {
            "model": self.model_id,
            "max_tokens": _MAX_TOKENS,
            "temperature": 0.0,
            "messages": [{"role": "user", "content": prompt}],
        }
        try:
            r = httpx.post(self.api_url, headers=headers, json=payload, timeout=_TIMEOUT)
        except httpx.RequestError as e:
            return json.dumps({"matched": False, "rationale": f"network: {e!r}"})
        if r.status_code >= 400:
            return json.dumps(
                {"matched": False, "rationale": f"http {r.status_code}: {r.text[:200]}"}
            )
        data = r.json()
        blocks = data.get("content") or []
        text = "".join(b.get("text", "") for b in blocks if b.get("type") == "text")
        return _safe_json_match(text)


# --------------------------------------------------------------------------- #
# OpenAI                                                                       #
# --------------------------------------------------------------------------- #


class OpenAIJudgeBackend(JudgeBackend):
    name: ClassVar[str] = "openai"
    api_url: ClassVar[str] = "https://api.openai.com/v1/chat/completions"
    default_model: ClassVar[str] = "gpt-5"

    def __init__(self, *, model_id: str | None = None) -> None:
        self.model_id = (
            model_id or os.getenv("SECBENCH_OPENAI_JUDGE_MODEL") or self.default_model
        )

    def complete(self, prompt: str) -> str:
        api_key = os.getenv("OPENAI_API_KEY")
        if not api_key:
            return json.dumps({"matched": False, "rationale": "no OPENAI_API_KEY"})
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }
        payload: dict[str, Any] = {
            "model": self.model_id,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0.0,
            "max_tokens": _MAX_TOKENS,
            "response_format": {"type": "json_object"},
        }
        try:
            r = httpx.post(self.api_url, headers=headers, json=payload, timeout=_TIMEOUT)
        except httpx.RequestError as e:
            return json.dumps({"matched": False, "rationale": f"network: {e!r}"})
        if r.status_code >= 400:
            return json.dumps(
                {"matched": False, "rationale": f"http {r.status_code}: {r.text[:200]}"}
            )
        data = r.json()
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
            model_id or os.getenv("SECBENCH_GEMINI_JUDGE_MODEL") or self.default_model
        )

    def complete(self, prompt: str) -> str:
        api_key = os.getenv("GEMINI_API_KEY")
        if not api_key:
            return json.dumps({"matched": False, "rationale": "no GEMINI_API_KEY"})
        url = self.api_url_tmpl.format(model=self.model_id, key=api_key)
        payload: dict[str, Any] = {
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {
                "temperature": 0.0,
                "maxOutputTokens": _MAX_TOKENS,
                "responseMimeType": "application/json",
            },
        }
        try:
            r = httpx.post(url, json=payload, timeout=_TIMEOUT)
        except httpx.RequestError as e:
            return json.dumps({"matched": False, "rationale": f"network: {e!r}"})
        if r.status_code >= 400:
            return json.dumps(
                {"matched": False, "rationale": f"http {r.status_code}: {r.text[:200]}"}
            )
        data = r.json()
        cands = data.get("candidates") or []
        text = ""
        if cands:
            parts = ((cands[0].get("content") or {}).get("parts")) or []
            text = "".join(p.get("text", "") for p in parts)
        return _safe_json_match(text)


# --------------------------------------------------------------------------- #
# Config loading                                                               #
# --------------------------------------------------------------------------- #


_BACKEND_CTORS = {
    "claude": ClaudeJudgeBackend,
    "openai": OpenAIJudgeBackend,
    "gemini": GeminiJudgeBackend,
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
            model: claude-sonnet-4-5
          - vendor: openai
            model: gpt-5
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
    for e in entries:
        vendor = str(e.get("vendor") or "").lower()
        ctor = _BACKEND_CTORS.get(vendor)
        if ctor is None:
            continue
        backends.append(ctor(model_id=e.get("model")))
    return backends


# Re-export for `from secbench.modes.judge_backends import ...`
__all__ = [
    "ClaudeJudgeBackend",
    "GeminiJudgeBackend",
    "OpenAIJudgeBackend",
    "load_judge_ensemble",
]


# Silence ruff about `time` — kept available for backends that want to record
# latency in subclasses without re-importing.
_ = time
