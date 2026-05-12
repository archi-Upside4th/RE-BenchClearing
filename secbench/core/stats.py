"""Evaluation metrics + bootstrap confidence intervals.

numpy only; no scipy dependency.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence

import numpy as np


def precision_recall_f1(tp: int, fp: int, fn: int) -> tuple[float, float, float]:
    precision = tp / (tp + fp) if (tp + fp) else 0.0
    recall = tp / (tp + fn) if (tp + fn) else 0.0
    f1 = (2 * precision * recall) / (precision + recall) if (precision + recall) else 0.0
    return precision, recall, f1


def mcc(tp: int, tn: int, fp: int, fn: int) -> float:
    """Matthews correlation coefficient."""

    num = tp * tn - fp * fn
    den = math.sqrt((tp + fp) * (tp + fn) * (tn + fp) * (tn + fn))
    if den == 0:
        return 0.0
    return num / den


def bootstrap_ci(
    samples: Sequence[float],
    statistic: Callable[[np.ndarray], float] = np.mean,
    *,
    n_iter: int = 10_000,
    ci: float = 0.95,
    seed: int | None = 0,
) -> tuple[float, float, float]:
    """Non-parametric bootstrap CI.

    Returns (point_estimate, lower, upper).
    """

    arr = np.asarray(samples, dtype=float)
    if arr.size == 0:
        return 0.0, 0.0, 0.0
    rng = np.random.default_rng(seed)
    point = float(statistic(arr))
    idx = rng.integers(0, arr.size, size=(n_iter, arr.size))
    boot = np.array([statistic(arr[i]) for i in idx], dtype=float)
    alpha = (1 - ci) / 2
    lo = float(np.quantile(boot, alpha))
    hi = float(np.quantile(boot, 1 - alpha))
    return point, lo, hi


def cluster_bootstrap_ci(
    sample_values: Sequence[float],
    cluster_ids: Sequence[object],
    statistic: Callable[[np.ndarray], float] = np.mean,
    *,
    n_iter: int = 10_000,
    ci: float = 0.95,
    seed: int | None = 0,
) -> tuple[float, float, float]:
    """Cluster bootstrap — resample clusters (incidents), not individual trials.

    `sample_values[i]` is associated with `cluster_ids[i]`.
    """

    if len(sample_values) != len(cluster_ids):
        raise ValueError("sample_values and cluster_ids must align")
    if not sample_values:
        return 0.0, 0.0, 0.0

    vals = np.asarray(sample_values, dtype=float)
    cids = np.asarray(cluster_ids, dtype=object)

    # group values by cluster id
    groups: dict[object, list[float]] = {}
    for v, c in zip(vals, cids, strict=True):
        groups.setdefault(c, []).append(float(v))
    unique = list(groups.keys())
    arrs = [np.array(groups[c], dtype=float) for c in unique]

    rng = np.random.default_rng(seed)
    point = float(statistic(vals))
    boot = np.empty(n_iter, dtype=float)
    for k in range(n_iter):
        picked = rng.integers(0, len(unique), size=len(unique))
        sampled = np.concatenate([arrs[i] for i in picked]) if picked.size else vals
        boot[k] = statistic(sampled)
    alpha = (1 - ci) / 2
    lo = float(np.quantile(boot, alpha))
    hi = float(np.quantile(boot, 1 - alpha))
    return point, lo, hi
