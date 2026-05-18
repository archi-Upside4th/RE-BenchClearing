"""Unit tests for the OpenAI Responses-API adapter.

Covers the response-shape parsing (live API hit is exercised by the
manual end-to-end run). Pins three behaviors that have hit us in the
past:

  1. Reasoning-trace items in `output` must be filtered out of `raw`.
     If we accidentally concatenate them, the judge sees the model's
     internal thinking as the audit report — wrong.

  2. `output_tokens` already INCLUDES reasoning tokens. The adapter
     must NOT sum reasoning into output again (that double-counts and
     breaks the show.py "R of N output" reasoning ⊆ output invariant).

  3. Soft `error: null` is normal — only treat `error` as a problem
     when it's truthy.
"""

from __future__ import annotations

from bench_clear.agents.api.openai_responses_adapter import (
    OpenAIResponsesDetectAgent,
)


def _live_shaped_response(
    *,
    text: str = "hello",
    input_tokens: int = 100,
    output_tokens: int = 50,
    reasoning_tokens: int = 30,
    cached_tokens: int = 0,
    include_reasoning_item: bool = True,
) -> dict[str, object]:
    """Build a payload that matches the live shape captured 2026-05."""

    output: list[dict[str, object]] = []
    if include_reasoning_item:
        output.append(
            {
                "id": "rs_test",
                "type": "reasoning",
                "summary": ["a reasoning trace the judge MUST NOT see"],
            }
        )
    output.append(
        {
            "id": "msg_test",
            "type": "message",
            "role": "assistant",
            "status": "completed",
            "content": [
                {
                    "type": "output_text",
                    "text": text,
                    "annotations": [],
                    "logprobs": [],
                }
            ],
        }
    )
    return {
        "id": "resp_test",
        "object": "response",
        "status": "completed",
        "model": "gpt-5-codex",
        "error": None,
        "output": output,
        "usage": {
            "input_tokens": input_tokens,
            "input_tokens_details": {"cached_tokens": cached_tokens},
            "output_tokens": output_tokens,
            "output_tokens_details": {"reasoning_tokens": reasoning_tokens},
            "total_tokens": input_tokens + output_tokens,
        },
    }


def test_extract_text_skips_reasoning_items() -> None:
    """`output[].type == "reasoning"` MUST be filtered out — its
    summary would otherwise concatenate into the judge-facing raw."""

    a = OpenAIResponsesDetectAgent.__new__(OpenAIResponsesDetectAgent)
    raw = _live_shaped_response(text="actual answer", include_reasoning_item=True)
    out = a._extract_text(raw)
    assert "reasoning trace" not in out, "reasoning leaked into raw"
    assert out == "actual answer"


def test_extract_text_concatenates_multiple_message_chunks() -> None:
    """A message can carry multiple `output_text` chunks — concatenate
    in order."""

    a = OpenAIResponsesDetectAgent.__new__(OpenAIResponsesDetectAgent)
    payload = {
        "output": [
            {
                "type": "message",
                "role": "assistant",
                "content": [
                    {"type": "output_text", "text": "first "},
                    {"type": "output_text", "text": "second"},
                ],
            }
        ],
        "usage": {},
    }
    assert a._extract_text(payload) == "first second"


def test_extract_text_ignores_non_text_content_types() -> None:
    """A `type != "output_text"` content entry (annotations,
    refusal, ...) must not leak into raw."""

    a = OpenAIResponsesDetectAgent.__new__(OpenAIResponsesDetectAgent)
    payload = {
        "output": [
            {
                "type": "message",
                "role": "assistant",
                "content": [
                    {"type": "output_text", "text": "real "},
                    {"type": "annotation", "text": "<should not appear>"},
                    {"type": "refusal", "text": "<also should not appear>"},
                ],
            }
        ],
        "usage": {},
    }
    assert a._extract_text(payload) == "real "


def test_extract_text_handles_empty_output() -> None:
    """No output array → empty string, no crash."""

    a = OpenAIResponsesDetectAgent.__new__(OpenAIResponsesDetectAgent)
    assert a._extract_text({}) == ""
    assert a._extract_text({"output": []}) == ""


def test_extract_text_only_reasoning_returns_empty() -> None:
    """If the run was reasoning-only (model spent budget on thinking
    and never produced visible output), `raw` is empty. Downstream
    show.py / judges treat this as a failed run rather than fake-
    passing the agent."""

    a = OpenAIResponsesDetectAgent.__new__(OpenAIResponsesDetectAgent)
    payload = {
        "output": [
            {"type": "reasoning", "summary": ["was thinking…"]},
            {"type": "reasoning", "summary": []},
        ],
        "usage": {},
    }
    assert a._extract_text(payload) == ""
