"""Static-site data export for the leaderboard frontend.

Reads `runs/jsonl/*.jsonl` and emits two kinds of JSON files:

  <out_dir>/leaderboard.json       — agent × model × mode summary grid
                                     (mean score, micro-averaged severity
                                     score, label breakdown, n_runs)
  <out_dir>/runs/<run-id>.json     — per-run detail (judges, PoC path,
                                     report path, score + severity breakdown)

Output is consumed by a static frontend (Astro / vanilla JS) — no
backend round-trip needed at view time. Re-run the export whenever new
runs land; the frontend redeploys against the refreshed JSON.

The schema is intentionally flat + JSON-only so it survives any
frontend stack swap and is greppable from the CLI without jq.
"""

from __future__ import annotations

import datetime as _dt
import json
from collections import defaultdict
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 2  # v2: added severity_score (per-run ratio + micro-avg cell)


def _load_run(path: Path) -> dict[str, Any] | None:
    """Pull the headline fields off one JSONL run file."""

    events: list[dict[str, Any]] = []
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            events.append(json.loads(line))
    except (OSError, json.JSONDecodeError):
        return None

    out: dict[str, Any] = {
        "run_id": path.stem,
        "agent": None,
        "model": None,
        "task": None,
        "mode": None,
        "score": None,
        "label": None,
        "input_tokens": None,
        "output_tokens": None,
        "reasoning_tokens": None,
        "latency_s": None,
        "report_path": None,
        "poc_path": None,
        # Severity score (detect): the per-run weighted ratio plus its raw
        # numerator/denominator so the aggregate can micro-average across runs
        # (Σ sum / Σ total) rather than averaging ratios. None for runs without
        # severity (no manifest severities / no scorable judge findings).
        "severity_score": None,
        "severity_sum": None,
        "severity_total": None,
        "judges": [],
    }

    for ev in events:
        t = ev.get("event_type")
        p = ev.get("payload") or {}
        if t == "run_start":
            out["agent"] = p.get("agent")
            out["task"] = p.get("task")
            out["mode"] = p.get("mode")
        elif t == "agent_output":
            md = p.get("metadata") or {}
            out["model"] = md.get("model") or out["model"]
            out["input_tokens"] = md.get("input_tokens")
            out["output_tokens"] = md.get("output_tokens")
            out["reasoning_tokens"] = md.get("reasoning_tokens")
            out["latency_s"] = md.get("latency_s")
            out["report_path"] = p.get("report_path")
            out["poc_path"] = md.get("poc_archive_path")
        elif t == "grade":
            out["score"] = p.get("score")
            out["label"] = p.get("label")
            d = p.get("detail") or {}
            out["per_backend"] = d.get("per_backend") or []
            sev = d.get("severity_score")
            if isinstance(sev, dict):
                # `severity_score` = ensemble weighted ratio (≤1.0, may be
                # negative). `ensemble_sum` / `total` are the numerator /
                # denominator the aggregate micro-averages.
                out["severity_score"] = sev.get("severity_score")
                out["severity_sum"] = sev.get("ensemble_sum")
                out["severity_total"] = sev.get("total")
            # Exploit-mode-only fields, preserved verbatim for the
            # detail page; ignored by the summary aggregation.
            for k in ("poc_status", "captured_pct", "drained_pct"):
                if k in d:
                    out[k] = d[k]
    return out


def _aggregate(runs: list[dict[str, Any]]) -> dict[str, Any]:
    """Group runs by (agent, model) → per-mode mean score + counts."""

    bucket: dict[tuple[str, str], dict[str, list[dict[str, Any]]]] = defaultdict(
        lambda: defaultdict(list)
    )
    for r in runs:
        if r.get("agent") is None or r.get("mode") is None:
            continue
        if r.get("score") is None and r.get("label") in (None, "error"):
            # skip pure-error runs from the aggregate so an infra blip
            # doesn't drag the agent's average down.
            continue
        key = (r["agent"], r.get("model") or "")
        bucket[key][r["mode"]].append(r)

    agents: list[dict[str, Any]] = []
    for (agent, model), per_mode in sorted(bucket.items()):
        modes: dict[str, Any] = {}
        for mode, mode_runs in per_mode.items():
            scores = [r["score"] for r in mode_runs if isinstance(r.get("score"), int | float)]
            label_counts: dict[str, int] = defaultdict(int)
            for r in mode_runs:
                lab = r.get("label")
                if lab:
                    label_counts[lab] += 1
            # Severity score: MICRO-average across this cell's runs — pool the
            # raw numerators/denominators (Σ matrix-sum / Σ claim-count) rather
            # than averaging per-run ratios. This dilutes a single miss /
            # mislabel across the whole claim pool, so one slip doesn't tank
            # the cell; only systematic miscalibration moves it (and it can go
            # negative, exposed as-is). Runs without severity are skipped.
            sev_num = 0.0
            sev_den = 0.0
            n_sev = 0
            for r in mode_runs:
                s, t = r.get("severity_sum"), r.get("severity_total")
                if isinstance(s, int | float) and isinstance(t, int | float) and t:
                    sev_num += s
                    sev_den += t
                    n_sev += 1
            modes[mode] = {
                "n_runs": len(mode_runs),
                "mean_score": (sum(scores) / len(scores)) if scores else None,
                "label_breakdown": dict(label_counts),
                # Micro-averaged severity score over runs that carried it.
                # null when no run in this cell had a scorable severity.
                "severity_score": (sev_num / sev_den) if sev_den else None,
                "n_severity_scored": n_sev,
            }
        agents.append({"agent": agent, "model": model, "modes": modes})
    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": _dt.datetime.now(_dt.UTC).isoformat(),
        "agents": agents,
        "n_runs_total": len(runs),
    }


def export_leaderboard(
    runs_dir: Path | None = None,
    out_dir: Path = Path("public/data"),
) -> tuple[Path, list[Path]]:
    """Emit `leaderboard.json` + per-run detail files. Returns
    `(leaderboard_json_path, per_run_paths)`. `runs_dir` defaults to
    `<BENCH_CLEAR_RUNS_DIR>/jsonl`.
    """
    if runs_dir is None:
        from bench_clear.core.paths import jsonl_dir

        runs_dir = jsonl_dir()

    runs: list[dict[str, Any]] = []
    for p in sorted(runs_dir.glob("*.jsonl")):
        rec = _load_run(p)
        if rec is not None:
            runs.append(rec)

    out_dir.mkdir(parents=True, exist_ok=True)
    leaderboard = _aggregate(runs)
    leaderboard_path = out_dir / "leaderboard.json"
    leaderboard_path.write_text(
        json.dumps(leaderboard, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )

    runs_out_dir = out_dir / "runs"
    runs_out_dir.mkdir(parents=True, exist_ok=True)
    per_run_paths: list[Path] = []
    for r in runs:
        rp = runs_out_dir / f"{r['run_id']}.json"
        rp.write_text(
            json.dumps(r, indent=2, ensure_ascii=False), encoding="utf-8"
        )
        per_run_paths.append(rp)

    return leaderboard_path, per_run_paths


__all__ = ["export_leaderboard", "SCHEMA_VERSION"]
