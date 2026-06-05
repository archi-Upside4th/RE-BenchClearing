"""Severity scoring for detect mode.

Layered on top of the existing recall grader as an ADDITIVE signal: the
recall score (TP found vs not) is unchanged; severity_score is a single
normalized ratio in (≤1.0] graded purely off the 4x4 table —

    severity_score = Σ SEVERITY_MATRIX[ai][truth] (found TPs)
                     ───────────────────────────────────────────
                     Σ SEVERITY_MATRIX[truth][truth] (every claim)

The 2D `SEVERITY_MATRIX` scores how the agent labeled each found TP:

  rows    = AI-reported severity (Critical / High / Medium / Low)
  columns = ground-truth severity (Critical / High / Medium / Low)

Diagonal = 1.0 (right label → full credit). Off-diagonal cells are
intentionally asymmetric — overcalling Critical on a Low and undercalling a
Critical as Low are both penalized (<1.0, possibly negative), per the rubric
the authors agreed on. There is NO separate per-severity base weight: every
required claim is worth the same max (its diagonal = 1.0), so the denominator
is just the claim count read off the table. A required claim that is MISSED
earns 0 but still counts in the denominator, so the score folds coverage and
calibration into one number; a perfect run = 1.0. See `SEVERITY_MATRIX`.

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


class SeverityScoreResult:
    """Per-task severity-score summary.

    Carries the per-finding lookups so the analysis layer can rebuild
    the confusion matrix without re-running the judge.
    """

    __slots__ = (
        "scored",
        "sum",
        "avg",
        "total",
        "score",
        "per_finding",
        "skipped",
    )

    scored: int  # how many TPs contributed to the score
    sum: float  # Σ matrix[ai][truth] over scored TPs (numerator)
    avg: float  # sum / scored (0.0 when scored == 0)
    total: float  # Σ matrix[truth][truth] over ALL required claims (denominator)
    score: float | None  # sum / total — the severity score
    per_finding: list[dict[str, Any]]
    skipped: list[dict[str, Any]]  # TPs we couldn't score, with reason

    def __init__(
        self,
        scored: int,
        sum_: float,
        avg: float,
        total: float,
        score: float | None,
        per_finding: list[dict[str, Any]],
        skipped: list[dict[str, Any]],
    ) -> None:
        self.scored = scored
        self.sum = sum_
        self.avg = avg
        self.total = total
        self.score = score
        self.per_finding = per_finding
        self.skipped = skipped

    def to_dict(self) -> dict[str, Any]:
        return {
            "scored": self.scored,
            "sum": round(self.sum, 4),
            "avg": round(self.avg, 4),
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
    total = 0.0  # Σ matrix cells over scored TPs (numerator)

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

        # Credit = the matrix cell for how the agent labeled this TP. Correct
        # label → diagonal 1.0 (full credit); wrong label → off-diagonal cell
        # (<1.0, possibly negative). No per-severity base weight — every claim
        # is worth the same max (its diagonal = 1.0).
        total += cell
        scored_entries.append(
            {
                "title": title,
                "ai_severity": ai_sev,
                "truth_severity": truth_sev,
                "score": cell,
                "matched_claim_label": claim_label,
            }
        )

    n = len(scored_entries)
    avg = (total / n) if n else 0.0
    # Denominator: max achievable = every required claim found AND labeled
    # correctly = Σ matrix[truth][truth] (the diagonal, = 1.0 each) over all
    # claims that carry a truth severity. So denom == claim count, but we read
    # it off the table so it stays correct if the diagonal is ever retuned.
    denom = sum(
        SEVERITY_MATRIX[s][s] for s in truth_severity_by_label.values() if s in CANONICAL_LEVELS
    )
    score = (total / denom) if denom else None
    return SeverityScoreResult(
        scored=n,
        sum_=total,
        avg=avg,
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
    "CANONICAL_LEVELS",
    "SeverityScoreResult",
    "build_truth_severity_map",
    "lookup",
    "score_findings",
]
