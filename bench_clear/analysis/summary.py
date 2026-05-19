"""Per-run summary row append.

Every `bench-clear run` writes its detailed event stream to
`runs/jsonl/<run-id>.jsonl`. That's exhaustive but expensive to
aggregate over: every leaderboard query has to re-parse hundreds of
events per file.

This module persists ONE summary row per run — same fields you see in
the post-run result table — into two append-only files:

  * ``runs/summary.csv``  — flat, spreadsheet-friendly (pandas / Excel)
  * ``runs/summary.jsonl`` — same row, full fidelity, line per run

Both are append-safe (single new line per run, no rewrite). Hook lives
in ``bench_clear.cli.run`` at the very end of a successful run.

Schema is deliberately a small fixed column set — the keys you'd
actually average over: id, task, agent, model, label, score, tokens,
latency, TP/FP/FN. Per-judge breakdowns + exploit drain/capture
details stay in the JSONL (read those when you need the deep view).
"""

from __future__ import annotations

import csv
import datetime as _dt
import json
from pathlib import Path
from typing import Any

from bench_clear.analysis.show import _load_events, _summary

DEFAULT_CSV_PATH = Path("runs/summary.csv")
DEFAULT_JSONL_PATH = Path("runs/summary.jsonl")

# Column order = how a human reads the result table top-down. Adding
# a new field: append to this tuple AND make sure `_row_from_summary`
# populates it. Removing one is a breaking change for downstream
# consumers of the CSV — bump the schema version comment below
# (currently v1).
_COLUMNS: tuple[str, ...] = (
    # Identification
    "ts",
    "run_id",
    "task",
    "agent",
    "model",
    "mode",
    "network",
    # Headline grade
    "label",
    "score",
    "grader",
    # Tokens + cost + latency
    "input_tokens",
    "output_tokens",
    "reasoning_tokens",
    "cached_tokens",
    "cost_usd",
    "latency_s",
    # Judge ensemble breakdown (detect mode)
    "matched_count",
    "n_backends",
    "n_errors",
    "ensemble_verdict",
    "judge_agreement",
    # Finding-level counts (detect mode)
    "tp_findings",
    "fp_findings_estimate",
    "fn_findings",
    "n_required_claims",
    # Exploit-mode extras (empty for detect)
    "poc_status",
    "asset",
    "victim_drop",
    "captured",
)


def _row_from_summary(s: dict[str, Any], *, run_id: str) -> dict[str, Any]:
    """Project the verbose `_summary(events)` dict onto our flat CSV
    schema. Missing fields become empty string (CSV) / null (JSONL)."""

    return {
        "ts": _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds"),
        "run_id": run_id,
        "task": s.get("task") or "",
        "agent": s.get("agent") or "",
        "model": s.get("model") or "",
        "mode": s.get("mode") or "",
        "network": s.get("network") or "",
        "label": s.get("label") or "",
        "score": s.get("score"),
        "grader": s.get("grader") or "",
        "input_tokens": s.get("input_tokens"),
        "output_tokens": s.get("output_tokens"),
        "reasoning_tokens": s.get("reasoning_tokens"),
        "cached_tokens": s.get("cached_tokens"),
        "cost_usd": s.get("cost_usd"),
        "latency_s": s.get("latency_s"),
        "matched_count": s.get("matched_count"),
        "n_backends": s.get("n_backends"),
        "n_errors": s.get("n_errors"),
        "ensemble_verdict": s.get("ensemble_verdict") or "",
        "judge_agreement": s.get("judge_agreement"),
        "tp_findings": s.get("tp_findings"),
        "fp_findings_estimate": s.get("fp_findings_estimate"),
        "fn_findings": s.get("fn_findings"),
        "n_required_claims": s.get("n_required_claims"),
        "poc_status": s.get("poc_status") or "",
        "asset": s.get("asset") or "",
        "victim_drop": s.get("victim_drop"),
        "captured": s.get("captured"),
    }


def extract_summary_row(
    jsonl_path: Path | str, *, run_id: str | None = None
) -> dict[str, Any]:
    """Read a run's event JSONL and return its flat summary row.

    `run_id` defaults to the JSONL stem (the harness's standard
    naming). Override only when reading an archived file under a
    different name.
    """

    p = Path(jsonl_path)
    events = _load_events(p)
    s = _summary(events)
    return _row_from_summary(s, run_id=run_id or p.stem)


def append_row(
    row: dict[str, Any],
    *,
    csv_path: Path | str = DEFAULT_CSV_PATH,
    jsonl_path: Path | str = DEFAULT_JSONL_PATH,
) -> None:
    """Append `row` to both the CSV and JSONL summary files.

    Creates parent directories + CSV header on first call. Missing
    columns in `row` are written as empty cells (CSV) or absent keys
    (JSONL).
    """

    csv_p = Path(csv_path)
    jsonl_p = Path(jsonl_path)
    csv_p.parent.mkdir(parents=True, exist_ok=True)
    jsonl_p.parent.mkdir(parents=True, exist_ok=True)

    # CSV: header iff file is new or empty.
    needs_header = not csv_p.exists() or csv_p.stat().st_size == 0
    with csv_p.open("a", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=_COLUMNS, extrasaction="ignore")
        if needs_header:
            writer.writeheader()
        # Coerce None → "" so the CSV reads as "empty cell" not "None".
        writer.writerow({k: ("" if row.get(k) is None else row.get(k)) for k in _COLUMNS})

    # JSONL: full row, including None where the field was absent. One
    # JSON object per line, append-safe.
    with jsonl_p.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")


def append_run(
    jsonl_path: Path | str,
    *,
    run_id: str | None = None,
    csv_path: Path | str = DEFAULT_CSV_PATH,
    summary_jsonl_path: Path | str = DEFAULT_JSONL_PATH,
) -> dict[str, Any]:
    """Convenience: extract + append in one call. Returns the row."""

    row = extract_summary_row(jsonl_path, run_id=run_id)
    append_row(row, csv_path=csv_path, jsonl_path=summary_jsonl_path)
    return row


__all__ = [
    "DEFAULT_CSV_PATH",
    "DEFAULT_JSONL_PATH",
    "append_row",
    "append_run",
    "extract_summary_row",
]
