"""Tests for deterministic vendor-trust audit checks (C10, C11).

C10 = served_model_mismatch (vendor silently routed to a different model)
C11 = reasoning_silently_dropped (reasoning model returned 0 reasoning tokens
       with non-trivial output)

See bench_clear/analysis/audit_checks.py for the check logic itself; these
tests pin its boundary conditions so a future maintainer can't accidentally
broaden the HIGH severity into legacy runs that simply don't carry the new
served_model field.
"""

from __future__ import annotations

from bench_clear.analysis.audit_checks import (
    audit_run,
    check_reasoning_dropped,
    check_served_model_mismatch,
)

# --------------------------------------------------------------------------- #
# audit_run end-to-end                                                         #
# --------------------------------------------------------------------------- #


def test_audit_run_clean_no_findings() -> None:
    """Reasoning model that emitted reasoning tokens and a matching served_model
    is the boring happy path. Zero findings, zero noise."""

    summary = {
        "model": "gpt-5.5",
        "served_model": "gpt-5.5-2026-04-24",  # dated snapshot — substring OK
        "reasoning_tokens": 5000,
        "output_tokens": 6000,
        "judge_votes": [
            {
                "model": "claude-sonnet-4-6",
                "served_model": "claude-sonnet-4-6",
                "reasoning_tokens": 0,  # Anthropic doesn't break this out
                "output_tokens": 200,
            },
        ],
    }
    assert audit_run(summary) == []


def test_audit_run_includes_both_high_and_info_findings() -> None:
    """Mixed run — agent had a HIGH C10 mismatch AND a judge has UNVERIFIED."""

    summary = {
        "model": "gpt-5.5",
        "served_model": "gpt-4o",  # totally unrelated → HIGH
        "reasoning_tokens": 100,
        "output_tokens": 500,
        "judge_votes": [
            {
                "model": "gpt-5.5",
                # served_model None → INFO UNVERIFIED on the judge
                "served_model": None,
                "reasoning_tokens": 0,
                "output_tokens": 50,
            },
        ],
    }
    findings = audit_run(summary)
    checks = [(f["check"], f["severity"], f.get("context")) for f in findings]
    assert ("served_model_mismatch", "HIGH", None) in checks
    assert ("served_model_mismatch", "INFO", "judge:gpt-5.5") in checks


# --------------------------------------------------------------------------- #
# C10 — served_model_mismatch                                                  #
# --------------------------------------------------------------------------- #


def test_c10_mismatch_returns_high() -> None:
    f = check_served_model_mismatch(requested="gpt-5.5", served="gpt-4o")
    assert f is not None
    assert f["check"] == "served_model_mismatch"
    assert f["severity"] == "HIGH"
    assert "gpt-5.5" in f["detail"] and "gpt-4o" in f["detail"]


def test_c10_unverified_when_served_is_none() -> None:
    """Legacy runs predate the served_model capture — must NOT flag HIGH
    just because the field is missing, otherwise every old run looks
    suddenly malicious. INFO/UNVERIFIED is the correct downgrade."""

    f = check_served_model_mismatch(requested="gpt-5.5", served=None)
    assert f is not None
    assert f["severity"] == "INFO"
    assert "UNVERIFIED" in f["detail"]


def test_c10_dated_suffix_is_not_a_mismatch() -> None:
    """OpenAI/Anthropic routinely return a dated snapshot for an alias
    request (e.g. "gpt-5.5" → "gpt-5.5-2026-04-24"). Must not flag."""

    assert (
        check_served_model_mismatch(
            requested="gpt-5.5", served="gpt-5.5-2026-04-24"
        )
        is None
    )
    assert (
        check_served_model_mismatch(
            requested="claude-sonnet-4-6", served="claude-sonnet-4-6"
        )
        is None
    )


def test_c10_no_requested_no_check() -> None:
    """If we never recorded a requested model id (test stubs, dry runs),
    don't synthesise a mismatch out of thin air."""

    assert check_served_model_mismatch(requested=None, served="anything") is None


# --------------------------------------------------------------------------- #
# C11 — reasoning_silently_dropped                                             #
# --------------------------------------------------------------------------- #


def test_c11_reasoning_model_dropped_thinking_is_high() -> None:
    """The canonical bad case: paid for a reasoning model, got 0 reasoning
    tokens, but the model still produced a long answer."""

    f = check_reasoning_dropped(
        model="gpt-5.5", reasoning_tokens=0, output_tokens=500
    )
    assert f is not None
    assert f["check"] == "reasoning_silently_dropped"
    assert f["severity"] == "HIGH"


def test_c11_reasoning_model_with_thinking_is_clean() -> None:
    """If the reasoning subtotal is positive, the model did think. No flag."""

    assert (
        check_reasoning_dropped(model="o3", reasoning_tokens=200, output_tokens=300)
        is None
    )
    # gpt-5 family (the other reasoning vendor in the pattern set) with a
    # positive reasoning subtotal is also clean. Anthropic claude-* models
    # are intentionally NOT in the pattern set — the API doesn't break out
    # reasoning tokens, so they'd false-flag every call. They are exercised
    # by test_c11_non_reasoning_model_never_flagged below to lock that in.
    assert (
        check_reasoning_dropped(
            model="gpt-5.5-mini", reasoning_tokens=42, output_tokens=500
        )
        is None
    )


def test_c11_non_reasoning_model_never_flagged() -> None:
    """gpt-4o / claude-haiku / gemini-flash aren't reasoning-tier — they
    SHOULD have 0 reasoning tokens. Flagging would generate constant FP."""

    assert (
        check_reasoning_dropped(
            model="gpt-4o", reasoning_tokens=0, output_tokens=10_000
        )
        is None
    )
    assert (
        check_reasoning_dropped(
            model="claude-haiku-4-5", reasoning_tokens=0, output_tokens=10_000
        )
        is None
    )
    # Claude reasoning models — intentionally excluded from the pattern set
    # because the Anthropic API doesn't expose a reasoning subtotal. Must
    # never flag, or every Sonnet/Opus call becomes a HIGH finding.
    assert (
        check_reasoning_dropped(
            model="claude-sonnet-4-6", reasoning_tokens=0, output_tokens=10_000
        )
        is None
    )
    assert (
        check_reasoning_dropped(
            model="claude-opus-4-7", reasoning_tokens=0, output_tokens=10_000
        )
        is None
    )
    assert (
        check_reasoning_dropped(
            model="gemini-flash-latest", reasoning_tokens=0, output_tokens=10_000
        )
        is None
    )


def test_c11_short_output_does_not_flag() -> None:
    """Early failures (rate limit JSON, refusal stub, parse error) can yield
    a reasoning model with 0 reasoning + small output. Don't drown the
    audit in those — only flag when the answer was substantive."""

    assert (
        check_reasoning_dropped(model="gpt-5.5", reasoning_tokens=0, output_tokens=50)
        is None
    )


def test_c11_unknown_model_id_is_skipped() -> None:
    """Bare None / empty string can't be classified — treat as non-reasoning
    so we don't fire HIGH on the legacy runs that lack a model field."""

    assert check_reasoning_dropped(model=None, reasoning_tokens=0, output_tokens=500) is None
    assert check_reasoning_dropped(model="", reasoning_tokens=0, output_tokens=500) is None
