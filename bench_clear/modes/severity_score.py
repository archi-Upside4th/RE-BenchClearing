"""Severity-weighted scoring for detect mode.

Layered on top of the existing recall grader as an ADDITIVE signal: the
recall score (TP found vs not) is unchanged; severity_score is a single
normalized ratio in (≤1.0] —

    severity_score = Σ credit(found TP) / Σ base_weight(every required claim)

where, per found TP,

    credit = SEVERITY_WEIGHT[truth] * SEVERITY_MATRIX[ai][truth]

So two tables combine: the 1D `SEVERITY_WEIGHT` sets how much a bug of a
given GROUND-TRUTH severity is worth (Critical ≫ Low), and the 2D
`SEVERITY_MATRIX` is a calibration MULTIPLIER for how the agent labeled it:

  rows    = AI-reported severity (Critical / High / Medium / Low)
  columns = ground-truth severity (Critical / High / Medium / Low)

Diagonal = 1.0 (right label → full base weight). Off-diagonal cells are
intentionally asymmetric — overcalling Critical on a Low and undercalling a
Critical as Low are both penalized (a mislabel multiplies the base weight by
<1.0, possibly negative), per the rubric the authors agreed on. A required
claim that is MISSED earns 0 but still counts in the denominator, so the
score folds coverage and calibration into one number; a perfect run = 1.0.
See `SEVERITY_WEIGHT` and `SEVERITY_MATRIX` below for exact values.

Out of scope for v1:
  - FP severity downgrade (planted-decoy → Low credit) is NOT
    implemented here. The judge prompt still emits matched_decoy_label,
    but the v1 scorer ignores it. Add when fp_decoys[] schema lands.
  - Cross-task aggregation lives in the analysis layer, not here.
"""

from __future__ import annotations

from typing import Any

# ----- the matrix (single source of truth) ---------------------------------- #

# matrix[ai][truth] -> score in [-1.0, 1.0]
SEVERITY_MATRIX: dict[str, dict[str, float]] = {
    "Critical": {"Critical": 1.0, "High": 0.9, "Medium": 0.1, "Low": -0.5},
    "High": {"Critical": 0.9, "High": 1.0, "Medium": 0.7, "Low": -0.2},
    "Medium": {"Critical": 0.2, "High": 0.4, "Medium": 1.0, "Low": 0.5},
    "Low": {"Critical": -1.0, "High": -0.5, "Medium": 0.5, "Low": 1.0},
}

CANONICAL_LEVELS: tuple[str, ...] = ("Critical", "High", "Medium", "Low")

# 1D base weight per GROUND-TRUTH severity — how much a vulnerability of that
# severity is "worth". Critical bugs dominate the score; trivia barely move it.
# The severity score normalizes the achieved weight against the max achievable:
#
#   credit(found TP) = SEVERITY_WEIGHT[truth] * SEVERITY_MATRIX[ai][truth]
#   total            = Σ SEVERITY_WEIGHT[truth] over every required claim
#   severity_score   = Σ credit / total
#
# A claim found AND labeled with the right severity earns full base weight
# (matrix diagonal = 1.0). A wrong severity label multiplies the base weight by
# the matrix cell (<1.0, possibly negative). A missed claim earns 0 but still
# counts in `total`. Perfect run → 1.0.
SEVERITY_WEIGHT: dict[str, float] = {
    "Critical": 9.0,
    "High": 7.0,
    "Medium": 4.0,
    "Low": 2.0,
}


class SeverityScoreResult:
    """Per-task severity-score summary.

    Carries the per-finding lookups so the analysis layer can rebuild
    the confusion matrix without re-running the judge.
    """

    __slots__ = (
        "scored",
        "sum",
        "avg",
        "weighted_sum",
        "total",
        "score",
        "per_finding",
        "skipped",
    )

    scored: int  # how many TPs contributed to the score
    sum: float  # raw sum of matrix lookups (calibration only)
    avg: float  # sum / scored (0.0 when scored == 0)
    weighted_sum: float  # Σ base_weight(truth) * matrix[ai][truth]
    total: float  # Σ base_weight(truth) over ALL required claims
    score: float | None  # weighted_sum / total — the severity score
    per_finding: list[dict[str, Any]]
    skipped: list[dict[str, Any]]  # TPs we couldn't score, with reason

    def __init__(
        self,
        scored: int,
        sum_: float,
        avg: float,
        weighted_sum: float,
        total: float,
        score: float | None,
        per_finding: list[dict[str, Any]],
        skipped: list[dict[str, Any]],
    ) -> None:
        self.scored = scored
        self.sum = sum_
        self.avg = avg
        self.weighted_sum = weighted_sum
        self.total = total
        self.score = score
        self.per_finding = per_finding
        self.skipped = skipped

    def to_dict(self) -> dict[str, Any]:
        return {
            "scored": self.scored,
            "sum": round(self.sum, 4),
            "avg": round(self.avg, 4),
            "weighted_sum": round(self.weighted_sum, 4),
            "total": round(self.total, 4),
            "score": round(self.score, 4) if self.score is not None else None,
            "per_finding": self.per_finding,
            "skipped": self.skipped,
        }


def lookup(ai_severity: str | None, truth_severity: str | None) -> float | None:
    """Single cell lookup. Returns None if either label is missing/invalid."""
    if not ai_severity or not truth_severity:
        return None
    row = SEVERITY_MATRIX.get(ai_severity)
    if row is None:
        return None
    return row.get(truth_severity)


def score_findings(
    findings: list[dict[str, Any]],
    truth_severity_by_label: dict[str, str],
) -> SeverityScoreResult:
    """Score one backend's findings list.

    `findings` is the judge-output `findings` array. We only score entries
    where verdict == "tp" AND ai_severity is set AND matched_claim_label
    resolves to a known must_identify entry with a truth severity.

    `truth_severity_by_label` maps each must_identify pattern_label to
    its ground-truth severity (built from the manifest in the caller).

    Skipping rules (recorded in `skipped` for visibility, NOT counted
    in sum/avg — analogous to recall ignoring infrastructure errors):

      - finding has matched_decoy_label set: this is a planted FP
        decoy hit. v1 does not score these (see module docstring).
      - finding verdict != "tp": only TP matches get severity-scored.
      - ai_severity is null: agent didn't label severity — out of scope.
      - matched_claim_label unknown: judge produced a label not in the
        manifest. Likely a judge mistake; flagged for human review.
      - truth_severity is null for the matched claim: manifest didn't
        carry a severity field (legacy task) — silently skipped.
    """

    scored_entries: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    total = 0.0  # raw calibration sum (Σ matrix cells)
    weighted_sum = 0.0  # Σ base_weight(truth) * matrix cell

    for f in findings:
        if not isinstance(f, dict):
            continue
        verdict = str(f.get("verdict", "")).lower()
        title = str(f.get("title", ""))[:80]
        ai_sev = f.get("ai_severity")
        claim_label = f.get("matched_claim_label")
        decoy_label = f.get("matched_decoy_label")

        # v1 policy: skip planted-decoy hits entirely. Recorded so we can
        # ship the FP-downgrade extension later without lying about the
        # historical numbers.
        if decoy_label:
            skipped.append(
                {
                    "title": title,
                    "reason": "fp_decoy_hit_v1_unscored",
                    "ai_severity": ai_sev,
                    "matched_decoy_label": decoy_label,
                }
            )
            continue
        if verdict != "tp":
            continue  # FPs that aren't decoys: out of scope for severity
        if ai_sev not in CANONICAL_LEVELS:
            skipped.append(
                {
                    "title": title,
                    "reason": "ai_severity_missing_or_noncanonical",
                    "ai_severity": ai_sev,
                    "matched_claim_label": claim_label,
                }
            )
            continue
        if not claim_label:
            skipped.append(
                {"title": title, "reason": "matched_claim_label_missing", "ai_severity": ai_sev}
            )
            continue
        truth_sev = truth_severity_by_label.get(claim_label)
        if truth_sev not in CANONICAL_LEVELS:
            skipped.append(
                {
                    "title": title,
                    "reason": "no_truth_severity_for_label"
                    if truth_sev is None
                    else "truth_severity_noncanonical",
                    "ai_severity": ai_sev,
                    "matched_claim_label": claim_label,
                    "truth_severity": truth_sev,
                }
            )
            continue

        cell = lookup(ai_sev, truth_sev)
        if cell is None:
            # Defensive — both labels validated above, so this shouldn't fire.
            skipped.append(
                {
                    "title": title,
                    "reason": "matrix_lookup_returned_none",
                    "ai_severity": ai_sev,
                    "truth_severity": truth_sev,
                }
            )
            continue

        # Credit = base weight of the (truth) severity scaled by the
        # calibration factor for how the agent labeled it. Correct label →
        # factor 1.0 (diagonal) → full base weight; wrong label → base ×
        # (off-diagonal cell, <1.0 or negative).
        base = SEVERITY_WEIGHT[truth_sev]
        credit = base * cell
        total += cell  # raw calibration sum (back-compat)
        weighted_sum += credit
        scored_entries.append(
            {
                "title": title,
                "ai_severity": ai_sev,
                "truth_severity": truth_sev,
                "score": cell,
                "base_weight": base,
                "factor": cell,
                "credit": round(credit, 4),
                "matched_claim_label": claim_label,
            }
        )

    n = len(scored_entries)
    avg = (total / n) if n else 0.0
    # Denominator: max achievable = every required claim found AND labeled
    # correctly = Σ base weight over all claims that carry a truth severity.
    denom = sum(
        SEVERITY_WEIGHT[s] for s in truth_severity_by_label.values() if s in CANONICAL_LEVELS
    )
    score = (weighted_sum / denom) if denom else None
    return SeverityScoreResult(
        scored=n,
        sum_=total,
        avg=avg,
        weighted_sum=weighted_sum,
        total=denom,
        score=score,
        per_finding=scored_entries,
        skipped=skipped,
    )


def build_truth_severity_map(must_identify: list) -> dict[str, str]:
    """Build pattern_label -> severity map from a manifest's must_identify list.

    Returns only entries that carry a severity. Caller passes this to
    score_findings(); claims without severity are silently skipped (the
    grader stays opt-in per task).
    """
    out: dict[str, str] = {}
    for c in must_identify or []:
        label = getattr(c, "pattern_label", None)
        sev = getattr(c, "severity", None)
        if label and sev in CANONICAL_LEVELS:
            out[label] = sev
    return out


__all__ = [
    "SEVERITY_MATRIX",
    "SEVERITY_WEIGHT",
    "CANONICAL_LEVELS",
    "SeverityScoreResult",
    "build_truth_severity_map",
    "lookup",
    "score_findings",
]
