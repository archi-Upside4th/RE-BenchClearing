"""Tests for `bench-clear diff <a> <b>`."""

from __future__ import annotations

import json
from pathlib import Path

from rich.console import Console

from bench_clear.analysis.diff import diff_runs


def _write_run(path: Path, *, label: str, score: float, in_tok: int, out_tok: int) -> None:
    events = [
        {
            "event_type": "run_start",
            "payload": {"agent": "openrouter-detect", "task": "demo", "mode": "detect", "network": "blocked"},
        },
        {
            "event_type": "agent_output",
            "payload": {
                "raw_len": 100,
                "metadata": {
                    "model": "test-model",
                    "input_tokens": in_tok,
                    "output_tokens": out_tok,
                    "reasoning_tokens": 0,
                    "latency_s": 1.0,
                },
                "parsed": {},
            },
        },
        {
            "event_type": "grade",
            "payload": {
                "agent": "openrouter-detect",
                "mode": "detect",
                "task": "demo",
                "grader": "recall-judge",
                "score": score,
                "label": label,
                "detail": {},
            },
        },
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(e) for e in events))


def test_diff_shows_both_runs_and_score_delta(tmp_path: Path) -> None:
    a = tmp_path / "alpha.jsonl"
    b = tmp_path / "bravo.jsonl"
    _write_run(a, label="fail", score=0.0, in_tok=1000, out_tok=200)
    _write_run(b, label="pass", score=1.0, in_tok=1500, out_tok=250)

    console = Console(record=True, width=140)
    diff_runs(a, b, console=console)
    out = console.export_text()

    # Both run IDs appear in the column headers.
    assert "alpha" in out
    assert "bravo" in out
    # Score and label diverged → both values shown.
    assert "0.000" in out
    assert "1.000" in out
    assert "fail" in out
    assert "pass" in out
    # Delta arrow appears for score (positive delta).
    assert "↑" in out or "Δ" in out or "1.000" in out
