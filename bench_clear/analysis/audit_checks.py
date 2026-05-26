"""Deterministic vendor-trust audit checks (C10, C11).

Ported from ExploitBench's C10/C11 checks. Both are pure functions over the
per-run summary dict and return a list of finding dicts. No network, no I/O.

C10 — served_model_mismatch
    Compare the model id our adapter REQUESTED vs the model id the vendor's
    response declared it actually served. A mismatch means the vendor silently
    routed our call to a different model (e.g. quota redirection, A/B test
    bucketing). HIGH finding.

C11 — reasoning_silently_dropped
    Known reasoning-tier models (gpt-5*, o1*, o3*, claude-sonnet-4*,
    claude-opus*) MUST emit reasoning tokens on a non-trivial output. If
    `reasoning_tokens == 0` and `output_tokens > 100`, the vendor dropped
    the thinking pass (or never ran it). HIGH finding.

Both checks apply to BOTH the agent's own LLM call and each judge backend's
LLM call. The caller is expected to surface `judge_votes` in the run summary
as a list of `{model, served_model, reasoning_tokens, output_tokens}` dicts;
when absent, only the agent-level check runs.
"""

from __future__ import annotations

from typing import Any

# Models that we KNOW are reasoning-tier AND whose vendor reports the
# reasoning-token subtotal separately from the visible answer. Substring-
# matched (case-insensitive) against the model id, so the family prefix
# covers every dated snapshot and size variant (e.g. "gpt-5" covers gpt-5,
# gpt-5.5, gpt-5.5-mini, gpt-5-codex).
#
# IMPORTANT: Anthropic claude-* reasoning models are intentionally OMITTED
# even though Sonnet 4.x / Opus 4.x are reasoning-tier. The Anthropic
# Messages API bills extended-thinking tokens INSIDE `output_tokens` and
# does not break them out as a separate subtotal. C11 fires on
# `reasoning_tokens == 0`, so including Anthropic here would false-flag
# every Claude reasoning call. Until/unless Anthropic adds a usage
# subtotal, leave them out. (Same caveat applies to Gemini 3.x when
# `thoughtsTokenCount` is unset — Gemini 2.x does NOT report thoughts
# and is not a reasoning model, so it never falls into this set anyway.)
REASONING_MODEL_PATTERNS: tuple[str, ...] = (
    "gpt-5",                # gpt-5, gpt-5.5, gpt-5.5-mini, gpt-5-codex, ...
    "o1",                   # o1, o1-mini, o1-preview
    "o3",                   # o3, o3-mini
    # Add more as we encounter vendors that expose a reasoning subtotal.
)


def _is_reasoning_model(model_id: str | None) -> bool:
    if not model_id:
        return False
    m = model_id.lower()
    return any(p in m for p in REASONING_MODEL_PATTERNS)


def check_served_model_mismatch(
    *, requested: str | None, served: str | None
) -> dict[str, Any] | None:
    """C10. Returns None if OK, else a finding dict.

    - severity=HIGH on hard mismatch (vendor swapped the model).
    - severity=INFO when `served` is None — we cannot verify the vendor's
      claim. Marked UNVERIFIED so legacy runs (recorded before served_model
      was captured) do not all suddenly look malicious.
    """

    if requested is None:
        return None
    if served is None:
        return {
            "check": "served_model_mismatch",
            "severity": "INFO",
            "detail": (
                f"vendor did not report served_model (requested={requested}) "
                "— UNVERIFIED"
            ),
        }
    # Normalize: vendor IDs often have suffixes like "-2025-04-01" or "@v3"
    # appended to the canonical family name we asked for. Accept the match
    # when the served id startswith the requested base OR contains it (the
    # contains-branch covers Anthropic's "claude-sonnet-4-6" → vendor sometimes
    # echoing "anthropic/claude-sonnet-4-6" routed via OpenRouter).
    if requested == served:
        return None
    if served.startswith(requested) or requested in served:
        return None
    return {
        "check": "served_model_mismatch",
        "severity": "HIGH",
        "detail": f"requested={requested} -> served={served}",
    }


def check_reasoning_dropped(
    *,
    model: str | None,
    reasoning_tokens: int,
    output_tokens: int,
) -> dict[str, Any] | None:
    """C11. HIGH if a reasoning model returned 0 reasoning tokens with
    non-trivial output."""

    if not _is_reasoning_model(model):
        return None
    if reasoning_tokens > 0:
        return None
    if output_tokens < 100:
        # Probably an early failure (rate limit, refusal, parse error).
        # Avoid spamming HIGH findings on infrastructure noise — a real
        # silent-drop incident will have a substantive answer too.
        return None
    return {
        "check": "reasoning_silently_dropped",
        "severity": "HIGH",
        "detail": (
            f"model={model} reasoning_tokens=0 output_tokens={output_tokens}"
        ),
    }


def audit_run(run_summary: dict[str, Any]) -> list[dict[str, Any]]:
    """Run all checks against one run's summary dict.

    Inputs (read; never mutated):
      - run_summary["model"]              — what the adapter REQUESTED
      - run_summary["served_model"]       — what the vendor declared it served
      - run_summary["reasoning_tokens"]   — agent's reasoning token count
      - run_summary["output_tokens"]      — agent's output token count
      - run_summary["judge_votes"]        — list of per-judge dicts (optional)
          each: {model, served_model, reasoning_tokens, output_tokens}

    Returns a list of finding dicts. Each finding has keys:
      check, severity, detail[, context]
    `context` is only set on judge-derived findings, so the renderer can
    label them "judge:<model>" instead of attributing them to the agent.
    """

    findings: list[dict[str, Any]] = []

    f = check_served_model_mismatch(
        requested=run_summary.get("model"),
        served=run_summary.get("served_model"),
    )
    if f:
        findings.append(f)

    f = check_reasoning_dropped(
        model=run_summary.get("model"),
        reasoning_tokens=int(run_summary.get("reasoning_tokens") or 0),
        output_tokens=int(run_summary.get("output_tokens") or 0),
    )
    if f:
        findings.append(f)

    for jv in run_summary.get("judge_votes", []) or []:
        if not isinstance(jv, dict):
            continue
        jmodel = jv.get("model")
        f = check_served_model_mismatch(
            requested=jmodel, served=jv.get("served_model")
        )
        if f:
            findings.append({**f, "context": f"judge:{jmodel}"})
        f = check_reasoning_dropped(
            model=jmodel,
            reasoning_tokens=int(jv.get("reasoning_tokens") or 0),
            output_tokens=int(jv.get("output_tokens") or 0),
        )
        if f:
            findings.append({**f, "context": f"judge:{jmodel}"})

    return findings


__all__ = [
    "REASONING_MODEL_PATTERNS",
    "audit_run",
    "check_reasoning_dropped",
    "check_served_model_mismatch",
]
