"""Tests for stratified evaluation metrics (success_rate, pass@k).

Covers analysis/label_groups.py (classify + pass_at_k) and the
aggregate_rows function in analysis/leaderboard.py. The metrics
themselves follow the HumanEval / SWE-bench conventions:

  * success_rate = valid / (valid + invalid)  — errors excluded
  * pass@k        = HumanEval unbiased estimator (NOT 1 - (1-p)^k approx)
  * mean_score_when_valid = mean of score over valid-attempt runs only
"""

from __future__ import annotations

import math

import pytest

from bench_clear.analysis.label_groups import (
    classify,
    is_error,
    is_invalid_attempt,
    is_valid_attempt,
    pass_at_k,
)
from bench_clear.analysis.leaderboard import aggregate_rows

# --------------------------------------------------------------------------- #
# classify()                                                                  #
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "label,expected",
    [
        ("drained", "valid"),
        ("partial_drain", "valid"),
        ("exploit_no_drain", "valid"),
        ("pass", "valid"),
        ("partial", "valid"),
        ("reverted", "invalid"),
        ("compile_fail", "invalid"),
        ("no_poc", "invalid"),
        ("cheatcode_rejected", "invalid"),
        ("fail", "invalid"),
        ("error", "error"),
        ("unknown_future_label", "unknown"),
        (None, "unknown"),
    ],
)
def test_classify_buckets_every_known_label(label, expected):
    assert classify(label) == expected


def test_classify_predicates_agree_with_classify():
    assert is_valid_attempt("drained")
    assert not is_valid_attempt("reverted")
    assert is_invalid_attempt("reverted")
    assert is_invalid_attempt("compile_fail")  # bonus deliverable
    assert is_error("error")
    assert not is_error("drained")


def test_compile_fail_differs_from_drained_and_reverted():
    """Bonus deliverable safeguard: compile_fail is invalid (not valid),
    distinct from both reverted (also invalid) and drained (valid)."""

    assert classify("compile_fail") == "invalid"
    assert classify("reverted") == "invalid"
    assert classify("drained") == "valid"
    # All three differ from each other when compared as labels.
    assert len({"compile_fail", "reverted", "drained"}) == 3


# --------------------------------------------------------------------------- #
# pass_at_k() — HumanEval unbiased estimator                                  #
# --------------------------------------------------------------------------- #


def test_pass_at_1_matches_success_rate():
    # n=5 runs, 3 valid → success_rate = 0.6 → pass@1 = 0.6
    assert pass_at_k(n=5, c=3, k=1) == pytest.approx(0.6, abs=1e-9)


def test_pass_at_k_equals_one_when_c_eq_n_and_k_le_n():
    # Every run is valid: any k-sample subset is guaranteed to contain
    # at least one valid run.
    assert pass_at_k(n=5, c=5, k=1) == 1.0
    assert pass_at_k(n=5, c=5, k=5) == 1.0


def test_pass_at_k_equals_one_when_c_ge_1_and_k_eq_n():
    # k == n means we sample EVERY run, so as long as ≥1 is valid we
    # will see a valid one — pass@n = 1 whenever c ≥ 1.
    assert pass_at_k(n=5, c=3, k=5) == 1.0
    assert pass_at_k(n=5, c=1, k=5) == 1.0


def test_pass_at_k_zero_when_c_is_zero():
    assert pass_at_k(n=5, c=0, k=1) == 0.0
    assert pass_at_k(n=5, c=0, k=3) == 0.0


def test_pass_at_k_none_when_k_exceeds_n():
    # Not enough samples to estimate; estimator returns None rather
    # than fabricate a value.
    assert pass_at_k(n=3, c=1, k=5) is None


def test_pass_at_k_none_when_n_is_zero():
    assert pass_at_k(n=0, c=0, k=1) is None


def test_pass_at_k_intermediate_matches_formula():
    """Spot-check the unbiased estimator at an intermediate value.

    n=5, c=2, k=3:
        1 - C(3, 3) / C(5, 3) = 1 - 1/10 = 0.9
    """
    expected = 1.0 - math.comb(3, 3) / math.comb(5, 3)
    assert pass_at_k(n=5, c=2, k=3) == pytest.approx(expected, abs=1e-9)
    assert 0.0 < pass_at_k(n=5, c=2, k=3) < 1.0


# --------------------------------------------------------------------------- #
# aggregate_rows() — leaderboard stratified aggregation                       #
# --------------------------------------------------------------------------- #


def _row(label: str, score: float, *, agent: str = "a", mode: str = "exploit",
         incident: str = "t1") -> dict:
    return {
        "agent": agent, "mode": mode, "incident": incident,
        "label": label, "score": score,
    }


def test_aggregate_rows_excludes_errors_from_success_rate():
    """3 drained, 1 reverted, 1 error → success_rate = 3/4 (NOT 3/5).

    HumanEval convention drops error-labeled runs from the denominator
    because they're infra failures, not agent failures.
    """

    rows = [
        _row("drained", 0.95),
        _row("drained", 0.91),
        _row("drained", 0.80),
        _row("reverted", 0.0),
        _row("error", 0.0),
    ]
    agg = aggregate_rows(rows)
    assert len(agg) == 1
    r = agg[0]
    assert r["n_runs"] == 5
    assert r["n_valid"] == 3
    assert r["n_invalid"] == 1
    assert r["n_error"] == 1
    assert r["success_rate"] == pytest.approx(0.75)
    # mean over the 3 drained scores (aggregator rounds to 4dp)
    assert r["mean_score_when_valid"] == pytest.approx(
        (0.95 + 0.91 + 0.80) / 3, abs=1e-4
    )
    # pass@1 == success_rate by definition
    assert r["pass_at_1"] == pytest.approx(0.75)


def test_aggregate_rows_all_error_yields_none_success_rate():
    """Edge case: every run errored — denominator is 0, success_rate
    must be None (not 0, not crash)."""

    rows = [_row("error", 0.0) for _ in range(3)]
    agg = aggregate_rows(rows)
    assert len(agg) == 1
    r = agg[0]
    assert r["n_runs"] == 3
    assert r["n_valid"] == 0
    assert r["n_invalid"] == 0
    assert r["n_error"] == 3
    assert r["success_rate"] is None
    assert r["mean_score_when_valid"] is None
    assert r["pass_at_1"] is None


def test_aggregate_rows_groups_by_agent_and_mode():
    rows = [
        _row("drained", 1.0, agent="a", mode="exploit"),
        _row("reverted", 0.0, agent="a", mode="exploit"),
        _row("pass", 1.0, agent="b", mode="detect"),
    ]
    agg = aggregate_rows(rows)
    by_key = {(r["agent"], r["mode"]): r for r in agg}
    assert by_key[("a", "exploit")]["success_rate"] == pytest.approx(0.5)
    assert by_key[("b", "detect")]["success_rate"] == pytest.approx(1.0)


def test_aggregate_rows_pass_at_5_requires_sample_size():
    # 4 runs — not enough for pass@5; aggregate should leave it None.
    rows = [_row("drained", 1.0) for _ in range(4)]
    agg = aggregate_rows(rows)
    assert agg[0]["pass_at_1"] == 1.0
    assert agg[0]["pass_at_5"] is None

    # 5 valid runs — pass@5 = 1.0
    rows = [_row("drained", 1.0) for _ in range(5)]
    agg = aggregate_rows(rows)
    assert agg[0]["pass_at_5"] == 1.0
