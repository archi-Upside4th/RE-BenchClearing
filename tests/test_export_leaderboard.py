"""Tests for `bench-clear export-leaderboard`."""

from __future__ import annotations

import json
from pathlib import Path

from bench_clear.analysis.export_leaderboard import export_leaderboard


def _write_run(path: Path, *, agent: str, model: str, mode: str, score: float, label: str) -> None:
    events = [
        {
            "event_type": "run_start",
            "payload": {"agent": agent, "task": "synth", "mode": mode, "network": "blocked"},
        },
        {
            "event_type": "agent_output",
            "payload": {
                "raw_len": 100,
                "metadata": {
                    "model": model,
                    "input_tokens": 1000,
                    "output_tokens": 200,
                    "reasoning_tokens": 50,
                    "latency_s": 5.0,
                },
                "parsed": {},
            },
        },
        {
            "event_type": "grade",
            "payload": {
                "agent": agent,
                "mode": mode,
                "task": "synth",
                "grader": "recall-judge",
                "score": score,
                "label": label,
                "detail": {},
            },
        },
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(e) for e in events))


def test_export_aggregates_runs_per_agent_per_mode(tmp_path: Path) -> None:
    runs_dir = tmp_path / "runs"
    _write_run(runs_dir / "a1.jsonl", agent="agent-x", model="m1", mode="detect", score=0.8, label="pass")
    _write_run(runs_dir / "a2.jsonl", agent="agent-x", model="m1", mode="detect", score=0.6, label="partial")
    _write_run(runs_dir / "b1.jsonl", agent="agent-y", model="m2", mode="exploit", score=0.0, label="no_poc")

    out_dir = tmp_path / "public" / "data"
    lb_path, run_paths = export_leaderboard(runs_dir=runs_dir, out_dir=out_dir)

    lb = json.loads(lb_path.read_text())
    assert lb["n_runs_total"] == 3
    assert lb["schema_version"] >= 1
    agents = {a["agent"]: a for a in lb["agents"]}
    assert agents["agent-x"]["modes"]["detect"]["n_runs"] == 2
    assert abs(agents["agent-x"]["modes"]["detect"]["mean_score"] - 0.7) < 1e-9
    assert agents["agent-y"]["modes"]["exploit"]["label_breakdown"] == {"no_poc": 1}

    # Per-run files exist with all summary fields.
    assert len(run_paths) == 3
    sample = json.loads(run_paths[0].read_text())
    assert sample["agent"]
    assert sample["score"] is not None
    assert "reasoning_tokens" in sample


def test_export_excludes_pure_error_runs_from_average(tmp_path: Path) -> None:
    """An infra-error run (label=error, score=None) shouldn't drag the
    agent's mean_score down."""

    runs_dir = tmp_path / "runs"
    _write_run(runs_dir / "ok.jsonl", agent="a", model="m", mode="detect", score=1.0, label="pass")
    # error run — no usable score
    p = runs_dir / "err.jsonl"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(
        json.dumps({
            "event_type": "grade",
            "payload": {"agent": "a", "mode": "detect", "task": "t",
                        "grader": "recall-judge", "score": None, "label": "error",
                        "detail": {}},
        })
    )

    out_dir = tmp_path / "out"
    lb_path, _ = export_leaderboard(runs_dir=runs_dir, out_dir=out_dir)
    lb = json.loads(lb_path.read_text())
    detect = lb["agents"][0]["modes"]["detect"]
    # Only 1 usable run — error filtered out.
    assert detect["n_runs"] == 1
    assert detect["mean_score"] == 1.0
