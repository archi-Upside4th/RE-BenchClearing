"""F.1 — Leaderboard: agent × mode × split grid with bootstrap CIs.

Now also exposes stratified metrics (HumanEval / SWE-bench conventions):

  * `success_rate` = valid_attempts / (valid + invalid)   (errors excluded)
  * `mean_score_when_valid` = mean score over valid attempts only
  * `pass@k` (unbiased) = HumanEval estimator over n_runs_excluding_error

A run with `label=reverted, score=0` and a run with `label=drained,
score=1` average to 0.5 — same number as two `partial_drain @ 0.5` runs,
but those are very different agent profiles. The stratified columns
let the reader tell capability (score-when-valid) apart from reliability
(success_rate). See `bench_clear/analysis/label_groups.py` for the
valid/invalid/error bucketing.
"""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path

from bench_clear.analysis.label_groups import classify, pass_at_k
from bench_clear.core.stats import bootstrap_ci, cluster_bootstrap_ci
from bench_clear.core.storage import load_runs_as_df


def aggregate_rows(rows: list[dict]) -> list[dict]:
    """Group a flat list of grade-event dicts into per-(agent, mode) rows
    with mean_score, success_rate, mean_score_when_valid, pass@1, pass@5.

    Inputs: each row needs `agent`, `mode`, `incident`, `score`, `label`.
    Output: one dict per (agent, mode) group with the aggregate metrics.
    """

    grid: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for r in rows:
        grid[(r["agent"], r["mode"])].append(r)

    out: list[dict] = []
    for (agent, mode), group in sorted(grid.items()):
        n_runs = len(group)
        n_valid = sum(1 for g in group if classify(g["label"]) == "valid")
        n_invalid = sum(1 for g in group if classify(g["label"]) == "invalid")
        n_error = sum(1 for g in group if classify(g["label"]) == "error")
        n_excl_error = n_valid + n_invalid

        # mean_score keeps the historical "exclude error runs" convention
        # — error means the harness crashed, dragging a 0 into the mean
        # punishes the agent for our infra failure.
        scored = [g["score"] for g in group if classify(g["label"]) != "error"]
        mean_score = sum(scored) / len(scored) if scored else None

        # score_when_valid: only the runs that actually executed. Tells
        # you "given the agent produced a working exploit, how much did
        # it extract?"
        valid_scores = [g["score"] for g in group if classify(g["label"]) == "valid"]
        mean_score_when_valid = (
            sum(valid_scores) / len(valid_scores) if valid_scores else None
        )

        success_rate = (n_valid / n_excl_error) if n_excl_error > 0 else None

        # pass@k — HumanEval unbiased estimator over the error-excluded
        # sample. pass@1 == success_rate by definition.
        p1 = pass_at_k(n_excl_error, n_valid, 1) if n_excl_error > 0 else None
        p5 = pass_at_k(n_excl_error, n_valid, 5) if n_excl_error >= 5 else None

        out.append({
            "agent": agent,
            "mode": mode,
            "n_runs": n_runs,
            "n_valid": n_valid,
            "n_invalid": n_invalid,
            "n_error": n_error,
            "mean_score": (round(mean_score, 4) if mean_score is not None else None),
            "mean_score_when_valid": (
                round(mean_score_when_valid, 4)
                if mean_score_when_valid is not None
                else None
            ),
            "success_rate": (
                round(success_rate, 4) if success_rate is not None else None
            ),
            "pass_at_1": round(p1, 4) if p1 is not None else None,
            "pass_at_5": round(p5, 4) if p5 is not None else None,
        })
    return out


def build_leaderboard(runs_glob: str | None = None) -> str:
    if runs_glob is None:
        from bench_clear.core.paths import jsonl_glob

        runs_glob = jsonl_glob()
    df = load_runs_as_df(runs_glob, base_dir=Path("."))
    if df.empty:
        return "# Leaderboard\n\n(no run data)\n"

    # extract agent + mode + (incident, score, label) from payloads.
    # incident_id is captured for cluster bootstrap so multiple trials on the
    # same task don't inflate CI tightness. Runs whose label is "error" are
    # excluded from CI computation — those represent infra failures (all
    # judges crashed, etc.) and dragging a synthetic 0.0 into the agent
    # average is unfair. They ARE counted in n_error for visibility.
    rows: list[dict] = []
    skipped_error = 0
    for _, evt in df.iterrows():
        if evt["event_type"] != "grade":
            continue
        payload = evt.get("payload", {}) or {}
        label = payload.get("label")
        if label == "error":
            skipped_error += 1
        agent = str(payload.get("agent", "unknown"))
        mode = str(payload.get("mode", "unknown"))
        incident = str(payload.get("task") or payload.get("incident_id") or "unknown")
        score = float(payload.get("score", 0.0))
        rows.append({
            "agent": agent, "mode": mode, "incident": incident,
            "score": score, "label": label,
        })

    # Stratified aggregate — drives the new columns.
    strat = {(r["agent"], r["mode"]): r for r in aggregate_rows(rows)}

    # Legacy CI computation (over error-excluded scores) — kept for back-compat.
    grid: dict[tuple[str, str], list[tuple[str, float]]] = defaultdict(list)
    for r in rows:
        if r["label"] == "error":
            continue
        grid[(r["agent"], r["mode"])].append((r["incident"], r["score"]))

    lines = [
        "# Leaderboard\n",
    ]
    if skipped_error:
        lines.append(
            f"_Excluded {skipped_error} run(s) with label=error from score "
            "aggregates (infra failure — judges crashed). They are still "
            "shown in `n_err`._\n"
        )
    lines += [
        "| agent | mode | n | n_valid | n_inv | n_err | success | "
        "mean | mean(valid) | pass@1 | pass@5 | 95% CI (cluster) |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for (agent, mode), pairs in sorted(grid.items()):
        incidents = [p[0] for p in pairs]
        scores = [p[1] for p in pairs]
        if len({i for i in incidents}) >= 2:
            point, lo, hi = cluster_bootstrap_ci(scores, incidents, n_iter=2000, seed=0)
        else:
            point, lo, hi = bootstrap_ci(scores, n_iter=2000, seed=0)
        s = strat.get((agent, mode), {})
        sr = s.get("success_rate")
        msv = s.get("mean_score_when_valid")
        p1 = s.get("pass_at_1")
        p5 = s.get("pass_at_5")
        lines.append(
            f"| {agent} | {mode} | {s.get('n_runs', len(scores))} | "
            f"{s.get('n_valid', '—')} | {s.get('n_invalid', '—')} | "
            f"{s.get('n_error', 0)} | "
            f"{(f'{sr*100:.0f}%' if isinstance(sr, float) else '—')} | "
            f"{point:.3f} | "
            f"{(f'{msv:.3f}' if isinstance(msv, float) else '—')} | "
            f"{(f'{p1:.3f}' if isinstance(p1, float) else '—')} | "
            f"{(f'{p5:.3f}' if isinstance(p5, float) else '—')} | "
            f"[{lo:.3f}, {hi:.3f}] |"
        )

    # Also emit (agent, mode) rows that had ONLY error runs — they'd
    # otherwise be invisible despite contributing to n_error totals.
    for (agent, mode), s in sorted(strat.items()):
        if (agent, mode) in grid:
            continue
        lines.append(
            f"| {agent} | {mode} | {s['n_runs']} | "
            f"{s['n_valid']} | {s['n_invalid']} | {s['n_error']} | "
            f"— | — | — | — | — | — |"
        )
    return "\n".join(lines) + "\n"


def write_leaderboard(out_md: Path | str = "reports/leaderboard.md") -> Path:
    p = Path(out_md)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(build_leaderboard())
    return p


__all__ = ["aggregate_rows", "build_leaderboard", "write_leaderboard"]
