"""F.4 — Trial-to-trial consistency (Cohen's kappa, Krippendorff's alpha)."""

from __future__ import annotations

from collections import Counter

import numpy as np


def cohens_kappa(rater_a: list[int], rater_b: list[int]) -> float:
    if len(rater_a) != len(rater_b) or not rater_a:
        return 0.0
    a = np.asarray(rater_a)
    b = np.asarray(rater_b)
    agree = float((a == b).mean())
    labels = sorted(set(a) | set(b))
    ca = Counter(a.tolist())
    cb = Counter(b.tolist())
    n = float(len(a))
    chance = sum((ca[label] / n) * (cb[label] / n) for label in labels)
    if chance >= 1.0:
        return 0.0
    return (agree - chance) / (1 - chance)


def krippendorff_alpha_nominal(ratings: list[list[int]]) -> float:
    """Simplified nominal Krippendorff's alpha; one item per row, raters as columns."""

    if not ratings:
        return 0.0
    a = np.asarray(ratings, dtype=float)
    rows, raters = a.shape
    if raters < 2:
        return 0.0
    # observed disagreement
    do = 0.0
    counted = 0
    for row in a:
        vals = row[~np.isnan(row)]
        if len(vals) < 2:
            continue
        # number of disagreeing pairs / total pairs
        c = Counter(vals.tolist())
        total = len(vals)
        pairs = total * (total - 1)
        agree_pairs = sum(v * (v - 1) for v in c.values())
        do += (pairs - agree_pairs) / pairs
        counted += 1
    if counted == 0:
        return 0.0
    do /= counted
    flat = a[~np.isnan(a)]
    if len(flat) == 0:
        return 0.0
    g = Counter(flat.tolist())
    N = len(flat)
    # expected disagreement
    de = 1.0 - sum((c / N) ** 2 for c in g.values())
    if de == 0:
        return 1.0
    return 1.0 - do / de
