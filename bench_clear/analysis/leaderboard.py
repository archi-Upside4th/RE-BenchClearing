"""F.1 — Leaderboard: agent × mode × split grid with bootstrap CIs."""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path

from bench_clear.core.stats import bootstrap_ci, cluster_bootstrap_ci
from bench_clear.core.storage import load_runs_as_df


def build_leaderboard(runs_glob: str = "runs/jsonl/*.jsonl") -> str:
    df = load_runs_as_df(runs_glob, base_dir=Path("."))
    if df.empty:
        return "# Leaderboard\n\n(no run data)\n"

    # extract agent + mode + (incident, score) from payloads.
    # incident_id is captured for cluster bootstrap so multiple trials on the
    # same task don't inflate CI tightness. Runs whose label is "error" are
    # excluded — those represent infra failures (all judges crashed, etc.)
    # and dragging a synthetic 0.0 into the agent average is unfair.
    rows: list[tuple[str, str, str, float]] = []
    skipped_error = 0
    for _, evt in df.iterrows():
        if evt["event_type"] != "grade":
            continue
        payload = evt.get("payload", {}) or {}
        if payload.get("label") == "error":
            skipped_error += 1
            continue
        agent = str(payload.get("agent", "unknown"))
        mode = str(payload.get("mode", "unknown"))
        incident = str(payload.get("task") or payload.get("incident_id") or "unknown")
        score = float(payload.get("score", 0.0))
        rows.append((agent, mode, incident, score))

    grid: dict[tuple[str, str], list[tuple[str, float]]] = defaultdict(list)
    for agent, mode, incident, score in rows:
        grid[(agent, mode)].append((incident, score))

    lines = [
        "# Leaderboard\n",
    ]
    if skipped_error:
        lines.append(
            f"_Excluded {skipped_error} run(s) with label=error "
            "(infra failure — judges crashed)._\n"
        )
    lines += [
        "| agent | mode | n | mean | 95% CI (cluster) |",
        "|---|---|---|---|---|",
    ]
    for (agent, mode), pairs in sorted(grid.items()):
        incidents = [p[0] for p in pairs]
        scores = [p[1] for p in pairs]
        # If we have at least 2 distinct clusters, use cluster bootstrap;
        # otherwise fall back to plain bootstrap (cluster_bootstrap_ci with
        # a single cluster has zero variance).
        if len({i for i in incidents}) >= 2:
            point, lo, hi = cluster_bootstrap_ci(scores, incidents, n_iter=2000, seed=0)
        else:
            point, lo, hi = bootstrap_ci(scores, n_iter=2000, seed=0)
        lines.append(
            f"| {agent} | {mode} | {len(scores)} | {point:.3f} | [{lo:.3f}, {hi:.3f}] |"
        )
    return "\n".join(lines) + "\n"


def write_leaderboard(out_md: Path | str = "reports/leaderboard.md") -> Path:
    p = Path(out_md)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(build_leaderboard())
    return p
