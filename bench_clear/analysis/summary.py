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
import json
from pathlib import Path
from typing import Any

from bench_clear.analysis.show import _load_events, _summary
from bench_clear.core.paths import summary_csv as _summary_csv
from bench_clear.core.paths import summary_jsonl as _summary_jsonl

# Lean column set: identification + grade + tokens/cost/latency +
# identification + grade + tokens/cost/latency + judge ensemble +
# per-finding counts (detect) + exploit outcome. ts/network/grader are
# intentionally dropped. Adding a field: append here AND populate it in
# `_row_from_summary`. (schema v2)
_COLUMNS: tuple[str, ...] = (
    # Identification
    "ts",                  # ISO timestamp (trial provenance)
    "run_id",
    "task",
    # `agent` = adapter id (provenance + internal leaderboard grouping).
    # `scaffold` + `model` are the measured-unit dimensions: the conceptual
    # "agent" = (scaffold, model). scaffold is the framework name for the CLI
    # runtimes (Claude Code / Codex / Hermes) and null for LLM-direct runs.
    "agent",
    "scaffold",
    "model",
    "mode",
    # Reasoning-effort knob (vendor-specific; "" when unset)
    "reasoning_effort",
    # Cell-4 skill experiment: `skill` = injected SKILL.md stem (null when no
    # skill → main ranking); `runtime` = "agent" (CLI scaffold) | "api"
    # (API-direct). The dashboard routes skill!=null trials to its Skills chart.
    "skill",
    "runtime",
    # Headline grade
    "label",
    "score",
    # Tokens + cost + latency
    "input_tokens",
    "output_tokens",
    "reasoning_tokens",
    "cached_tokens",
    "cost_usd",
    "latency_s",
    # NOTE: judge-ensemble plumbing (matched_count / n_backends / n_errors /
    # ensemble_verdict / judge_agreement) is intentionally NOT in the trial
    # feed — it's judge-internal diagnostics, unused by the dashboard, and
    # still fully retained in the per-run JSONL (grade.detail) for `bench
    # show` / analyze-fp / leaderboard.
    # Finding-level counts (detect mode)
    "tp_findings",
    "fp_findings_estimate",
    "fn_findings",
    "n_required_claims",
    # Severity score. `severity_score` is the headline matrix ratio
    # (Σ matrix[ai][truth] / Σ matrix[truth][truth], ensemble-median; ≤1.0).
    # `severity_total` is the denominator (Σ diagonal = claim count). Both null
    # unless the manifest carries severity on must_identify AND a judge
    # returned scorable TP findings.
    # See bench_clear/modes/severity_score.py.
    "severity_score",
    "severity_total",
    "severity_scored_count",
    # Exploit-mode extras (empty for detect)
    "poc_status",
    "asset",
    "victim_drop",
    "captured",
)


# CLI-runtime agents → their framework (scaffold) display name. Everything
# else (API-direct adapters, noop/empty) has no scaffold → LLM-direct.
_SCAFFOLD_BY_AGENT: dict[str, str] = {
    "claude-code": "Claude Code",
    "codex-cli": "Codex",
    "hermes": "Hermes",
}


def _scaffold_of(agent: str | None) -> str | None:
    """Framework name for a CLI-runtime agent, else None (LLM-direct)."""
    return _SCAFFOLD_BY_AGENT.get((agent or "").lower())


# Alias / floating-tag → canonical model id (must match the dashboard's model
# registry keys). The runtime model often carries a routing prefix
# ("openai-api/…", "openrouter/anthropic/…"), a free-tier suffix (":free"), or
# a vendor-CLI alias ("opus", "gemini-flash-latest") — none of which match the
# dashboard's canonical ids. The trial feed emits the canonical form so the
# board doesn't fragment one model into several rows. (Run JSONL keeps the raw
# id for provenance.)
_MODEL_ALIASES: dict[str, str] = {
    "opus": "claude-opus-4.8",
    "sonnet": "claude-sonnet-4.6",
    "gemini-flash-latest": "gemini-3.5-flash",
    "gemini-pro-latest": "gemini-3.1-pro",
    # deepseek-v4-pro / deepseek-v4-flash are NOT collapsed to a shared
    # "deepseek-v4": the measured agent model is specifically v4-pro and the
    # judge is v4-flash, so the dashboard must keep them distinct. Canonical
    # preserves the exact variant (matches bench-board's "deepseek-v4-pro" id).
}


def _canonical_model(model: str | None) -> str:
    """Normalize a runtime model id to the dashboard's canonical id."""
    if not model:
        return ""
    m = model.strip()
    if "/" in m:
        m = m.rsplit("/", 1)[-1]  # drop provider prefix (openai-api/, openrouter/anthropic/, …)
    if m.lower().endswith(":free"):
        m = m[: -len(":free")]  # OpenRouter free-tier suffix
    key = m.lower()
    if key in _MODEL_ALIASES:
        return _MODEL_ALIASES[key]
    for suf in ("-preview", "-latest"):  # floating tags
        if key.endswith(suf):
            return m[: -len(suf)]
    return m


def _row_from_summary(s: dict[str, Any], *, run_id: str) -> dict[str, Any]:
    """Project the verbose `_summary(events)` dict onto our flat CSV
    schema. Missing fields become empty string (CSV) / null (JSONL)."""

    return {
        "ts": s.get("ts") or "",
        "run_id": run_id,
        "task": s.get("task") or "",
        "agent": s.get("agent") or "",
        # scaffold + model = the measured-unit pair (the conceptual "agent").
        # null scaffold ⇒ LLM-direct (no coding-agent runtime).
        "scaffold": _scaffold_of(s.get("agent")),
        # Canonical model id (provider prefix / :free / vendor alias stripped)
        # so it matches the dashboard registry. Raw id stays in the run JSONL.
        "model": _canonical_model(s.get("model")),
        "mode": s.get("mode") or "",
        # Cell-4 skill experiment fields (dashboard Skills chart). `skill` is
        # the injected SKILL.md stem, null when none (→ main ranking). `runtime`
        # buckets the harness type.
        "skill": s.get("skill_name") or None,
        "runtime": "agent" if _scaffold_of(s.get("agent")) else "api",
        "reasoning_effort": s.get("reasoning_effort") or "",
        "label": s.get("label") or "",
        "score": s.get("score"),
        "input_tokens": s.get("input_tokens"),
        "output_tokens": s.get("output_tokens"),
        "reasoning_tokens": s.get("reasoning_tokens"),
        "cached_tokens": s.get("cached_tokens"),
        "cost_usd": s.get("cost_usd"),
        "latency_s": s.get("latency_s"),
        "tp_findings": s.get("tp_findings"),
        "fp_findings_estimate": s.get("fp_findings_estimate"),
        "fn_findings": s.get("fn_findings"),
        "n_required_claims": s.get("n_required_claims"),
        # Severity score. All scalars; `severity_score` / `severity_total` /
        # `severity_scored_count` are in _COLUMNS so they also reach the flat
        # CSV, the rest are JSONL-only context. None until a judge scores ≥1
        # TP against a manifest that carries must_identify severities.
        "severity_score": s.get("severity_score"),
        "severity_total": s.get("severity_total"),
        "severity_avg": s.get("severity_avg"),
        "severity_sum": s.get("severity_sum"),
        "severity_scored_count": s.get("severity_scored_count"),
        "severity_n_truth_claims": s.get("severity_n_truth_claims"),
        "severity_n_judges_scored": s.get("severity_n_judges_scored"),
        # False-positive category breakdown (detect). Dicts/lists, so these
        # ride in the JSONL trial feed only — deliberately NOT in `_COLUMNS`
        # (the flat CSV would stringify them). The dashboard ingests the
        # NDJSON, so `fp_by_category` / `fp_findings` reach it here.
        "fp_by_category": s.get("fp_by_category"),
        "fp_findings": s.get("fp_findings"),
        "poc_status": s.get("poc_status") or "",
        "asset": s.get("asset") or "",
        "victim_drop": s.get("victim_drop"),
        "captured": s.get("captured"),
    }


def extract_summary_row(jsonl_path: Path | str, *, run_id: str | None = None) -> dict[str, Any]:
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
    csv_path: Path | str | None = None,
    jsonl_path: Path | str | None = None,
) -> None:
    """Append `row` to both the CSV and JSONL summary files.

    Paths default to `<BENCH_CLEAR_RUNS_DIR>/summary.{csv,jsonl}`,
    resolved at call time. Creates parent directories + CSV header on
    first call. Missing columns become empty cells (CSV) / absent keys
    (JSONL).
    """

    csv_p = Path(csv_path) if csv_path is not None else _summary_csv()
    jsonl_p = Path(jsonl_path) if jsonl_path is not None else _summary_jsonl()
    csv_p.parent.mkdir(parents=True, exist_ok=True)
    jsonl_p.parent.mkdir(parents=True, exist_ok=True)

    # CSV: header iff file is new or empty.
    needs_header = not csv_p.exists() or csv_p.stat().st_size == 0
    # Schema-drift guard: if an existing CSV's header doesn't match the
    # current columns (e.g. _COLUMNS changed between runs), appending would
    # write every new row misaligned under the stale header. Rotate the old
    # file aside and start a fresh one rather than silently corrupting it.
    if not needs_header:
        expected = ",".join(_COLUMNS)
        with csv_p.open("r", encoding="utf-8") as fh:
            existing = fh.readline().rstrip("\r\n")
        if existing != expected:
            import time as _t

            backup = csv_p.with_name(f"{csv_p.stem}.{int(_t.time())}.bak{csv_p.suffix}")
            csv_p.rename(backup)
            import logging as _logging

            _logging.getLogger(__name__).warning(
                "summary schema changed; archived old %s → %s and started fresh",
                csv_p.name,
                backup.name,
            )
            needs_header = True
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
    csv_path: Path | str | None = None,
    summary_jsonl_path: Path | str | None = None,
) -> dict[str, Any]:
    """Convenience: extract + append in one call. Returns the row.
    Paths default to `<BENCH_CLEAR_RUNS_DIR>/summary.{csv,jsonl}`."""

    row = extract_summary_row(jsonl_path, run_id=run_id)
    append_row(row, csv_path=csv_path, jsonl_path=summary_jsonl_path)
    return row


__all__ = [
    "append_row",
    "append_run",
    "extract_summary_row",
]
