"""Unit tests for CLI-agent token-usage extraction.

The Docker-based end-to-end path is exercised manually (build images +
run against a real task); these tests pin the JSON / JSONL parsing so a
future vendor format tweak that quietly drops `usage` doesn't go
unnoticed.
"""

from __future__ import annotations

import json

from bench_clear.agents.cli.claude_code import ClaudeCodeAgent
from bench_clear.agents.cli.codex_cli import CodexCliAgent


# --------------------------------------------------------------------------- #
# Claude Code — single JSON object on stdout                                   #
# --------------------------------------------------------------------------- #


def _claude_stdout(**usage_overrides: int) -> str:
    """Synthesize what `claude --print --output-format json` would emit."""
    usage = {
        "input_tokens": 12345,
        "output_tokens": 678,
        "cache_read_input_tokens": 10000,
        "cache_creation_input_tokens": 2345,
    }
    usage.update(usage_overrides)
    return json.dumps(
        {
            "result": "Done. Wrote audit.md.",
            "session_id": "abc-123",
            "usage": usage,
            "total_cost_usd": 0.0234,
        }
    )


def test_claude_code_extracts_usage_from_json_stdout() -> None:
    """Happy path: a well-formed JSON payload yields all 4 token fields."""

    a = ClaudeCodeAgent.__new__(ClaudeCodeAgent)  # skip __init__ (needs yaml)
    out = a._extract_usage(_claude_stdout(), stderr="")
    assert out["input_tokens"] == 12345
    assert out["output_tokens"] == 678
    # Anthropic doesn't break out reasoning_tokens — billed within output.
    assert "reasoning_tokens" not in out
    assert out["cached_tokens"] == 10000


def test_claude_code_handles_missing_usage_block() -> None:
    """A JSON payload with no `usage` key yields an empty result rather
    than 0-filling — the base class then leaves all 4 metadata fields
    at 0 and show.py renders that as "0" explicitly."""

    a = ClaudeCodeAgent.__new__(ClaudeCodeAgent)
    payload = json.dumps({"result": "ok", "session_id": "x"})
    assert a._extract_usage(payload, stderr="") == {}


def test_claude_code_handles_non_json_stdout() -> None:
    """If the wrapper script falls back to text mode (or the CLI errors
    out before emitting JSON), the parser must not crash — return {}."""

    a = ClaudeCodeAgent.__new__(ClaudeCodeAgent)
    assert a._extract_usage("plain text — no JSON here", stderr="") == {}
    assert a._extract_usage("", stderr="") == {}


# --------------------------------------------------------------------------- #
# Codex CLI — JSONL event stream                                               #
# --------------------------------------------------------------------------- #


def _codex_jsonl(**usage_overrides: int) -> str:
    """Synthesize what `codex exec --json --full-auto` would emit."""

    usage = {
        "input_tokens": 24763,
        "cached_input_tokens": 24448,
        "output_tokens": 122,
        "reasoning_output_tokens": 50,
    }
    usage.update(usage_overrides)
    lines = [
        json.dumps({"type": "thread.started", "thread_id": "t-1"}),
        json.dumps({"type": "turn.started", "turn_id": "tu-1"}),
        json.dumps({"type": "item.reasoning", "text": "thinking…"}),
        json.dumps({"type": "item.assistant_message", "text": "Wrote audit.md"}),
        json.dumps({"type": "turn.completed", "usage": usage}),
    ]
    return "\n".join(lines) + "\n"


def test_codex_extracts_usage_from_jsonl_turn_completed() -> None:
    """turn.completed carries the usage object. output_tokens sums
    visible + reasoning so reasoning is a true subset of output —
    matching the show.py 'reasoning R of N output' phrasing."""

    a = CodexCliAgent.__new__(CodexCliAgent)
    out = a._extract_usage(_codex_jsonl(), stderr="")
    assert out["input_tokens"] == 24763
    assert out["cached_tokens"] == 24448
    # output_tokens is visible (122) + reasoning (50) = 172 so that
    # reasoning ⊆ output_tokens holds cross-vendor (matches our API
    # adapter normalization for gemini 3.x too).
    assert out["output_tokens"] == 172
    assert out["reasoning_tokens"] == 50


def test_codex_keeps_last_turn_completed_on_multi_step_runs() -> None:
    """A multi-turn codex run emits cumulative session totals on each
    turn.completed. Keep the LAST one (final cumulative state)."""

    a = CodexCliAgent.__new__(CodexCliAgent)
    lines = [
        json.dumps({"type": "turn.completed", "usage": {"input_tokens": 100, "output_tokens": 10}}),
        json.dumps({"type": "turn.completed", "usage": {"input_tokens": 250, "output_tokens": 30}}),
    ]
    out = a._extract_usage("\n".join(lines), stderr="")
    assert out["input_tokens"] == 250
    assert out["output_tokens"] == 30


def test_codex_handles_no_turn_completed_event() -> None:
    """If the run dies before turn.completed fires (network error,
    timeout), the parser returns {} rather than fabricating zeros."""

    a = CodexCliAgent.__new__(CodexCliAgent)
    lines = [
        json.dumps({"type": "thread.started"}),
        json.dumps({"type": "error", "message": "boom"}),
    ]
    assert a._extract_usage("\n".join(lines), stderr="") == {}


def test_codex_model_name_from_resolved_env() -> None:
    """`_model_name()` returns whatever CODEX_MODEL the wrapper
    received (post `_expand_env` of cli_agents.yaml). Show.py
    renders it as `codex-cli  (gpt-5-codex)` next to the agent."""

    from bench_clear.agents.cli.base import CliAgentConfig

    a = CodexCliAgent.__new__(CodexCliAgent)
    a.cfg = CliAgentConfig(
        image="bench-clear/agents/codex",
        invocation=["x"],
        extra_env={"CODEX_MODEL": "gpt-5-codex", "OPENAI_API_KEY": "sk-test"},
    )
    assert a._model_name() == "gpt-5-codex"


def test_codex_model_name_none_when_unset() -> None:
    """No CODEX_MODEL in cfg → return None so show.py prints just
    the agent name without a model parenthetical (instead of
    fabricating a default)."""

    from bench_clear.agents.cli.base import CliAgentConfig

    a = CodexCliAgent.__new__(CodexCliAgent)
    a.cfg = CliAgentConfig(
        image="bench-clear/agents/codex",
        invocation=["x"],
        extra_env={"OPENAI_API_KEY": "sk-test"},
    )
    assert a._model_name() is None


def test_codex_handles_malformed_jsonl_lines() -> None:
    """Garbage interleaved with valid lines must not crash the parser
    — skip the bad lines and still pick up the good turn.completed."""

    a = CodexCliAgent.__new__(CodexCliAgent)
    stdout = (
        "not json at all\n"
        + json.dumps({"type": "turn.started"})
        + "\n"
        + "{broken json"
        + "\n"
        + json.dumps({"type": "turn.completed", "usage": {"input_tokens": 50, "output_tokens": 5}})
        + "\n"
    )
    out = a._extract_usage(stdout, stderr="")
    assert out["input_tokens"] == 50
    assert out["output_tokens"] == 5
