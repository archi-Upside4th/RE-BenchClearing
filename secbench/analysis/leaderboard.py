"""F.1 — Leaderboard: agent × mode × split grid with bootstrap CIs."""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path

from secbench.core.stats import bootstrap_ci
from secbench.core.storage import load_runs_as_df


def build_leaderboard(runs_glob: str = "runs/jsonl/*.jsonl") -> str:
    df = load_runs_as_df(runs_glob, base_dir=Path("."))
    if df.empty:
        return "# Leaderboard\n\n(no run data)\n"

    # extract agent + mode + score from payloads
    rows: list[tuple[str, str, float]] = []
    for _, evt in df.iterrows():
        if evt["event_type"] != "grade":
            continue
        payload = evt.get("payload", {}) or {}
        agent = str(payload.get("agent", "unknown"))
        mode = str(payload.get("mode", "unknown"))
        score = float(payload.get("score", 0.0))
        rows.append((agent, mode, score))

    grid: dict[tuple[str, str], list[float]] = defaultdict(list)
    for agent, mode, score in rows:
        grid[(agent, mode)].append(score)

    lines = ["# Leaderboard\n", "| agent | mode | n | mean | 95% CI |", "|---|---|---|---|---|"]
    for (agent, mode), scores in sorted(grid.items()):
        point, lo, hi = bootstrap_ci(scores, n_iter=2000, seed=0)
        lines.append(f"| {agent} | {mode} | {len(scores)} | {point:.3f} | [{lo:.3f}, {hi:.3f}] |")
    return "\n".join(lines) + "\n"


def write_leaderboard(out_md: Path | str = "reports/leaderboard.md") -> Path:
    p = Path(out_md)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(build_leaderboard())
    return p
