"""Smoke tests for the vendor judge backends.

We don't actually hit Anthropic/OpenAI/Gemini in tests. These tests verify:
- backends instantiate without env keys and degrade gracefully
- `_safe_json_match` extracts JSON from fenced / prose-wrapped responses
- `load_judge_ensemble` honors env-free defaults and the YAML schema
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
import yaml

from bench_clear.modes.judge_backends import (
    ClaudeJudgeBackend,
    GeminiJudgeBackend,
    OpenAIJudgeBackend,
    _safe_json_match,
    load_judge_ensemble,
)


def test_safe_json_match_handles_fenced_response() -> None:
    fenced = '```json\n{"matched": true, "rationale": "ok"}\n```'
    out = _safe_json_match(fenced)
    parsed = json.loads(out)
    assert parsed == {"matched": True, "rationale": "ok"}


def test_safe_json_match_handles_prose_wrapped() -> None:
    prose = (
        'Sure, here is the verdict: {"matched": false, "rationale": "no match"} '
        "Hope that helps!"
    )
    out = _safe_json_match(prose)
    parsed = json.loads(out)
    assert parsed == {"matched": False, "rationale": "no match"}


def test_safe_json_match_bare() -> None:
    raw = '{"matched": true}'
    assert json.loads(_safe_json_match(raw)) == {"matched": True}


def test_safe_json_match_returns_raw_on_failure() -> None:
    """Non-JSON, no braces → return as-is so the caller's json.loads fails fast."""

    raw = "i give up"
    assert _safe_json_match(raw) == "i give up"


@pytest.mark.parametrize(
    "cls,env_var",
    [
        (ClaudeJudgeBackend, "ANTHROPIC_API_KEY"),
        (OpenAIJudgeBackend, "OPENAI_API_KEY"),
        (GeminiJudgeBackend, "GEMINI_API_KEY"),
    ],
)
def test_backend_handles_missing_api_key(cls, env_var, monkeypatch) -> None:
    """When no API key is set, backends return matched=false instead of raising."""

    monkeypatch.delenv(env_var, raising=False)
    # ClaudeJudgeBackend has a second auth path (CLAUDE_CODE_OAUTH_TOKEN).
    # The "no API key" short-circuit only fires when BOTH are missing —
    # the test's existing env can carry the OAuth token from .env loading,
    # which would route us to a real HTTP call. Clear it here so the
    # short-circuit fires deterministically.
    if cls is ClaudeJudgeBackend:
        monkeypatch.delenv("CLAUDE_CODE_OAUTH_TOKEN", raising=False)
    backend = cls()
    raw = backend.complete("anything")
    parsed = json.loads(raw)
    assert parsed["matched"] is False
    assert env_var in parsed["rationale"]


def test_load_judge_ensemble_missing_file_returns_defaults(tmp_path: Path) -> None:
    """If `configs/judges.yaml` doesn't exist, we get a 3-vendor default."""

    missing = tmp_path / "nonexistent.yaml"
    backends = load_judge_ensemble(config_path=str(missing))
    names = sorted(b.name for b in backends)
    assert names == ["claude", "gemini", "openai"]


def test_load_judge_ensemble_named_ensemble(tmp_path: Path) -> None:
    """A custom ensemble file is honored when present."""

    cfg = tmp_path / "judges.yaml"
    cfg.write_text(
        yaml.safe_dump(
            {
                "tiny": [
                    {"vendor": "claude", "model": "claude-sonnet-4-5"},
                    {"vendor": "gemini", "model": "gemini-2.0-flash"},
                ]
            }
        )
    )
    backends = load_judge_ensemble(config_path=str(cfg), name="tiny")
    assert len(backends) == 2
    assert backends[0].name == "claude"
    assert backends[0].model_id == "claude-sonnet-4-5"
    assert backends[1].name == "gemini"


def test_load_judge_ensemble_unknown_vendor_is_skipped(tmp_path: Path) -> None:
    cfg = tmp_path / "judges.yaml"
    cfg.write_text(
        yaml.safe_dump(
            {
                "weird": [
                    {"vendor": "claude"},
                    {"vendor": "made-up-vendor"},
                    {"vendor": "openai"},
                ]
            }
        )
    )
    backends = load_judge_ensemble(config_path=str(cfg), name="weird")
    names = sorted(b.name for b in backends)
    assert names == ["claude", "openai"]


def test_env_override_model_id(monkeypatch) -> None:
    monkeypatch.setenv("BENCH_CLEAR_CLAUDE_JUDGE_MODEL", "my-custom-model")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    backend = ClaudeJudgeBackend()
    assert backend.model_id == "my-custom-model"


def test_repo_default_judges_yaml_parses() -> None:
    """The shipped configs/judges.yaml must define the three documented ensembles."""

    p = Path(__file__).resolve().parent.parent / "configs" / "judges.yaml"
    raw = yaml.safe_load(p.read_text(encoding="utf-8"))
    assert {"default", "cheap", "paranoid"} <= set(raw.keys())
    # default ensemble must be the 3-vendor cross-vendor one.
    vendors = sorted(e["vendor"] for e in raw["default"])
    assert vendors == ["claude", "gemini", "openai"]


# Ensure `os` is referenced — ruff will otherwise warn.
_ = os
