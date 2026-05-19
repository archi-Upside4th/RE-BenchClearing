"""Unit tests for `bench_clear.analysis.summary`.

Per-run summary index is the input to every cross-run aggregate query
(averages by agent, by task, …). Two invariants:

  1. CSV header is written exactly once — on the file's first append.
     Concurrent runs producing duplicate headers would silently break
     pandas / Excel readers.
  2. JSONL preserves None as null (not the literal string "None") —
     downstream consumers distinguish "metric missing" from "metric
     was zero".
"""

from __future__ import annotations

import csv
import json
from pathlib import Path

from bench_clear.analysis.summary import append_row, append_run


def _write_minimal_jsonl(p: Path, *, run_id: str = "rtest") -> None:
    """Synthesize an event JSONL that show.py's _summary can parse."""

    events = [
        {
            "ts": "2026-05-19T00:00:00+00:00",
            "run_id": run_id,
            "event_type": "run_start",
            "payload": {
                "agent": "test-agent",
                "task": "test-task",
                "mode": "detect",
                "network": "blocked",
            },
        },
        {
            "ts": "2026-05-19T00:00:01+00:00",
            "run_id": run_id,
            "event_type": "agent_output",
            "payload": {
                "raw_len": 100,
                "metadata": {
                    "model": "fake-model",
                    "input_tokens": 1000,
                    "output_tokens": 200,
                    "reasoning_tokens": 50,
                    "cached_tokens": 100,
                    "latency_s": 1.234,
                    "cost_usd": 0.0,
                },
                "parsed": {},
            },
        },
        {
            "ts": "2026-05-19T00:00:02+00:00",
            "run_id": run_id,
            "event_type": "grade",
            "payload": {
                "agent": "test-agent",
                "task": "test-task",
                "mode": "detect",
                "grader": "recall-judge",
                "score": 0.667,
                "label": "partial",
                "detail": {
                    "matched_count": 2,
                    "n_backends": 3,
                    "n_active": 2,
                    "n_errors": 1,
                    "ensemble_verdict": "match",
                    "judge_agreement": 1.0,
                    "per_backend": [],
                },
            },
        },
        {
            "ts": "2026-05-19T00:00:03+00:00",
            "run_id": run_id,
            "event_type": "run_end",
            "payload": {"ok": True},
        },
    ]
    with p.open("w", encoding="utf-8") as fh:
        for e in events:
            fh.write(json.dumps(e) + "\n")


def test_append_run_writes_both_csv_and_jsonl(tmp_path: Path) -> None:
    jl = tmp_path / "run.jsonl"
    _write_minimal_jsonl(jl)
    csv_p = tmp_path / "summary.csv"
    json_p = tmp_path / "summary.jsonl"

    row = append_run(jl, csv_path=csv_p, summary_jsonl_path=json_p)
    assert row["run_id"] == "run"  # stem of run.jsonl
    assert row["agent"] == "test-agent"
    assert row["score"] == 0.667
    assert row["matched_count"] == 2
    assert row["reasoning_tokens"] == 50

    # CSV reads back with the right header + one data row.
    with csv_p.open("r", encoding="utf-8") as fh:
        reader = csv.DictReader(fh)
        rows = list(reader)
    assert len(rows) == 1
    assert rows[0]["agent"] == "test-agent"
    assert rows[0]["score"] == "0.667"

    # JSONL is one object per line, full fidelity (None survives as null).
    lines = json_p.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    parsed = json.loads(lines[0])
    assert parsed["score"] == 0.667
    # poc_status was absent from the event stream → CSV empty string,
    # JSONL empty string (we coerce only None → "" in the row dict).
    assert parsed["poc_status"] == ""


def test_csv_header_written_once_across_repeated_appends(tmp_path: Path) -> None:
    """Two appends must produce exactly ONE header line + two data
    lines — not duplicate the header each time."""

    csv_p = tmp_path / "summary.csv"
    json_p = tmp_path / "summary.jsonl"
    row1 = {"run_id": "a", "agent": "x", "score": 1.0}
    row2 = {"run_id": "b", "agent": "y", "score": 0.5}
    append_row(row1, csv_path=csv_p, jsonl_path=json_p)
    append_row(row2, csv_path=csv_p, jsonl_path=json_p)
    text = csv_p.read_text(encoding="utf-8")
    # The header literal "run_id," appears exactly once.
    assert text.count("run_id,") == 1
    # Two data rows under it.
    with csv_p.open("r", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    assert len(rows) == 2
    assert {r["run_id"] for r in rows} == {"a", "b"}


def test_jsonl_preserves_none_as_null(tmp_path: Path) -> None:
    """A metric that wasn't captured (None) must be JSON `null`, not
    the string 'None' or empty string. Downstream consumers
    distinguish 'metric missing' from 'metric was zero'."""

    csv_p = tmp_path / "summary.csv"
    json_p = tmp_path / "summary.jsonl"
    row = {"run_id": "x", "agent": "y", "score": None, "input_tokens": 0}
    append_row(row, csv_path=csv_p, jsonl_path=json_p)
    parsed = json.loads(json_p.read_text(encoding="utf-8").strip())
    assert parsed["score"] is None
    assert parsed["input_tokens"] == 0   # 0 stays 0, not coerced to None
