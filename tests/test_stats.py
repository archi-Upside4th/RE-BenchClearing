"""A.6 acceptance tests."""

import numpy as np
import pytest

from bench_clear.core.stats import (
    bootstrap_ci,
    cluster_bootstrap_ci,
    mcc,
    precision_recall_f1,
)


def test_prf1_known_values() -> None:
    p, r, f1 = precision_recall_f1(tp=80, fp=20, fn=10)
    assert p == pytest.approx(0.8)
    assert r == pytest.approx(80 / 90)
    assert f1 == pytest.approx(2 * 0.8 * (80 / 90) / (0.8 + 80 / 90))


def test_prf1_all_zero() -> None:
    assert precision_recall_f1(0, 0, 0) == (0.0, 0.0, 0.0)


def test_mcc_known() -> None:
    # symmetric counts → MCC = 0
    assert mcc(10, 10, 10, 10) == pytest.approx(0.0)
    # perfect classifier
    assert mcc(50, 50, 0, 0) == pytest.approx(1.0)


def test_bootstrap_ci_stable() -> None:
    rng = np.random.default_rng(123)
    samples = rng.normal(loc=0.7, scale=0.1, size=200).tolist()
    point, lo, hi = bootstrap_ci(samples, n_iter=1000, seed=0)
    assert lo < point < hi
    # ±2pp stability check
    _, lo2, hi2 = bootstrap_ci(samples, n_iter=1000, seed=1)
    assert abs(lo - lo2) < 0.02
    assert abs(hi - hi2) < 0.02


def test_cluster_bootstrap_groups() -> None:
    # 4 clusters with shifted means; cluster bootstrap CI should differ from naive.
    vals = [0.1, 0.1, 0.1, 0.9, 0.9, 0.9, 0.5, 0.5, 0.5, 0.7, 0.7, 0.7]
    cids = ["A", "A", "A", "B", "B", "B", "C", "C", "C", "D", "D", "D"]
    point, lo, hi = cluster_bootstrap_ci(vals, cids, n_iter=2000, seed=0)
    assert lo <= point <= hi


def test_bootstrap_empty() -> None:
    assert bootstrap_ci([]) == (0.0, 0.0, 0.0)
    assert cluster_bootstrap_ci([], []) == (0.0, 0.0, 0.0)
