"""Synonym index tests for ClaimMatch pattern-label expansion.

These verify:
- Symmetric expansion (any group member returns the whole group)
- Normalization (hyphens / underscores / spaces / case all collapse)
- Coverage of ClaraHacks dataset labels (sell-hook, uniswap-v3-callback, ...)
- Coverage of common smart-contract security taxonomy
- Unknown labels degrade to a single-token set
"""

from __future__ import annotations

import pytest

from bench_clear.modes.label_synonyms import SYNONYM_GROUPS, expand

# --------------------------------------------------------------------------- #
# Symmetric expansion                                                          #
# --------------------------------------------------------------------------- #


def test_unknown_label_returns_singleton() -> None:
    """Labels not in any group degrade gracefully."""

    result = expand("a-totally-made-up-bug-name")
    assert result == {"a totally made up bug name"}


def test_symmetric_reentrancy() -> None:
    """Canonical and any synonym both expand to the full group."""

    a = expand("reentrancy")
    b = expand("reentrant")
    c = expand("re-entrancy")
    assert a == b == c
    assert "reentrancy" in a
    assert "reentrant" in a
    assert "re entrancy" in a


def test_symmetric_via_synonym_lookup() -> None:
    """Looking up a non-canonical synonym still returns the canonical."""

    via_synonym = expand("xfn reentrancy")
    via_canonical = expand("cross-function-reentrancy")
    assert via_synonym == via_canonical


def test_hyphen_space_underscore_equivalence() -> None:
    """`missing-access-control` ≡ `missing access control` ≡ `missing_access_control`."""

    a = expand("missing-access-control")
    b = expand("missing access control")
    c = expand("MISSING_ACCESS_CONTROL")
    assert a == b == c
    assert "unauthorized access" in a


# --------------------------------------------------------------------------- #
# ClaraHacks dataset coverage                                                  #
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "label,expected_synonym",
    [
        # The labels below come from data/conversion/from_clarahacks.py's
        # _PATTERN_LABEL_HINTS table and from the actual ch-XXXX manifests.
        ("sell-hook-reserve-manipulation", "sell hook attack"),
        ("permissionless-transferfrom", "missing approval check"),
        ("uniswap-v3-callback-auth-missing", "v3 callback bypass"),
        ("solvency-check-bypass", "solvency bypass"),
        ("unchecked-overflow", "integer overflow"),
        ("oracle-manipulation", "price manipulation"),
        ("malformed-zk-verifier", "broken zk proof"),
        ("proxy-init-race", "uninitialized proxy"),
        ("lp-burn-misroute", "wrong burn recipient"),
        ("reentrancy", "reentrant"),
    ],
)
def test_clarahacks_labels_have_synonyms(label: str, expected_synonym: str) -> None:
    """Every label that the ClaraHacks converter emits expands to ≥2 members
    and includes a sensible paraphrase."""

    result = expand(label)
    assert len(result) >= 2, f"{label} should have synonyms, got {result}"
    assert expected_synonym in result, (
        f"{label} should expand to include {expected_synonym!r}, got {result}"
    )


# --------------------------------------------------------------------------- #
# Smart-contract security taxonomy coverage                                    #
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "canonical,paraphrase",
    [
        # Reentrancy family
        ("read-only-reentrancy", "view reentrancy"),
        ("cross-contract-reentrancy", "external contract reentrancy"),
        # Access control
        ("ownership-takeover", "owner hijack"),
        ("role-confusion", "wrong role check"),
        ("caller-authentication-bypass", "spoofed caller"),
        # Arithmetic
        ("precision-loss", "rounding error"),
        ("decimal-precision", "wrong decimals"),
        ("division-by-zero", "div by zero"),
        # Oracle
        ("stale-oracle", "outdated oracle"),
        ("twap-manipulation", "twap attack"),
        # MEV / Slippage
        ("front-running", "frontrunning"),
        ("missing-slippage-check", "no slippage protection"),
        ("just-in-time-liquidity", "jit liquidity"),
        # DoS
        ("denial-of-service", "griefing attack"),
        ("unbounded-loop", "gas griefing"),
        # Proxy / Storage
        ("delegatecall-to-untrusted", "arbitrary delegatecall"),
        ("storage-collision", "proxy storage clash"),
        # Signature
        ("signature-replay", "missing nonce"),
        ("signature-malleability", "ecdsa malleability"),
        # Tokens
        ("fee-on-transfer", "deflationary token"),
        ("first-depositor-inflation", "donation attack"),
        ("missing-return-check", "unchecked transfer"),
        # Time
        ("timelock-bypass", "timelock evasion"),
        # AMM
        ("reserve-manipulation", "pool reserve manipulation"),
        # Bridge
        ("message-replay", "cross chain replay"),
        # ZK
        ("weak-randomness", "predictable randomness"),
        # Logic
        ("state-desync", "accounting error"),
        ("wrong-require-condition", "inverted check"),
        ("missing-zero-check", "missing zero address check"),
    ],
)
def test_taxonomy_canonical_to_paraphrase(canonical: str, paraphrase: str) -> None:
    assert paraphrase in expand(canonical), (
        f"{canonical} should expand to include {paraphrase!r}"
    )


# --------------------------------------------------------------------------- #
# Integrity                                                                    #
# --------------------------------------------------------------------------- #


def test_no_empty_groups() -> None:
    for g in SYNONYM_GROUPS:
        assert len(g) >= 1, f"empty group: {g}"


def test_no_silly_single_word_groups() -> None:
    """Defensive: prevent bare generic words from sneaking in. A single-word
    group is suspicious — usually you want a compound phrase to avoid
    false-positive matches against unrelated discussion."""

    suspicious = ["overflow", "callback", "attack", "bug", "issue", "vulnerable"]
    for g in SYNONYM_GROUPS:
        for member in g:
            assert member.lower() not in suspicious, (
                f"Group {g} contains bare generic word {member!r} — would false-positive."
                " Prefer compound phrases (e.g. 'integer overflow' instead of 'overflow')."
            )


def test_groups_dont_silently_overlap() -> None:
    """Two distinct groups shouldn't share a member — that would mean two
    different vulnerability categories collapse into one for the matcher.
    The `_build_index` defensive merge handles it but we'd rather know."""

    seen: dict[str, int] = {}
    for i, g in enumerate(SYNONYM_GROUPS):
        from bench_clear.modes.label_synonyms import _norm

        for m in g:
            n = _norm(m)
            prev = seen.get(n)
            assert prev is None or prev == i, (
                f"Member {n!r} appears in group {prev} and group {i} — overlap."
            )
            seen[n] = i


def test_substring_match_via_grader_using_synonym() -> None:
    """End-to-end: ClaimMatch successfully matches an agent report that uses
    a synonym instead of the manifest's canonical label."""

    from pathlib import Path

    from bench_clear.core.task import Task
    from bench_clear.core.types import AgentOutput
    from bench_clear.modes.detect import ClaimMatchGrader

    fixtures = Path(__file__).resolve().parent.parent / "data" / "tasks" / "_fixtures"
    task = Task.from_dir(fixtures / "positive_ok.yaml")
    # Manifest has pattern_label='missing-access-control'. Report uses a
    # synonym ('unauthorized access') AND mentions file + function for
    # strong PASS to fire.
    report = "Vault.sol's withdraw allows unauthorized access by any caller."
    r = ClaimMatchGrader().grade(task, AgentOutput(raw=report))
    assert r.label == "pass"
    assert r.score == 1.0
