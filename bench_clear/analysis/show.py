"""Pretty-print run results — backs `bench-clear show`.

Two views:

- **Single run** (`show_run`): one detailed table per JSONL file showing
  agent metadata, the grade summary, and the per-backend judge votes.

- **Many-run summary** (`show_runs_table`): one row per run with columns
  agent / mode / task / score / label / agreement, plus a footer row of
  aggregate stats. Useful right after `bench-clear batch`.

Both use `rich.table.Table`. We avoid touching anything outside the JSONL
files — read-only consumers.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from rich.console import Console
from rich.table import Table


def _load_events(jsonl_path: Path) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for line in jsonl_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            events.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return events


def _summary(events: list[dict[str, Any]]) -> dict[str, Any]:
    """Pluck the headline numbers out of a run's event stream."""

    out: dict[str, Any] = {
        "agent": None,
        "task": None,
        "mode": None,
        "network": None,
        "model": None,
        "input_tokens": None,
        "output_tokens": None,
        "latency_s": None,
        "raw_len": None,
        "score": None,
        "label": None,
        "grader": None,
        "matched_count": None,
        "n_backends": None,
        "n_active": None,
        "n_errors": None,
        "claim_label": None,
        "claim_score": None,
        "agreement": None,
        "per_backend": [],
        "stopped_reason": None,
        "verdict_counts": None,
        "ensemble_verdict": None,
        "fp": None,
        # Per-finding counts from the deterministic ClaimMatch layer:
        #   tp_findings: ground-truth claims the agent hit
        #   fn_findings: ground-truth claims the agent missed
        # (We don't have a reliable FP-findings count without changing the
        # judge prompt to enumerate report findings — left as a TODO.)
        "tp_findings": None,
        "fn_findings": None,
        # Judge-derived FP-findings estimate (median across active judges
        # of the per-judge enumeration in their `findings` arrays). Only
        # populated when the prompt+judge round-trip actually returns one
        # — older runs / stub backends won't have it.
        "fp_findings_estimate": None,
    }
    for e in events:
        t = e.get("event_type")
        p = e.get("payload") or {}
        if t == "run_start":
            out["agent"] = p.get("agent")
            out["task"] = p.get("task")
            out["mode"] = p.get("mode")
            out["network"] = p.get("network")
        elif t == "agent_output":
            md = p.get("metadata") or {}
            out["model"] = md.get("model")
            out["input_tokens"] = md.get("input_tokens")
            out["output_tokens"] = md.get("output_tokens")
            out["latency_s"] = md.get("latency_s")
            out["raw_len"] = p.get("raw_len")
            out["stopped_reason"] = md.get("stopped_reason")
        elif t == "grade":
            d = p.get("detail") or {}
            out["score"] = p.get("score")
            out["label"] = p.get("label")
            out["grader"] = p.get("grader")
            out["matched_count"] = d.get("matched_count")
            out["n_backends"] = d.get("n_backends")
            out["n_active"] = d.get("n_active")
            out["n_errors"] = d.get("n_errors")
            cm = d.get("claim_match") or {}
            out["claim_label"] = cm.get("label")
            out["claim_score"] = cm.get("score")
            # Per-finding TP/FN counts. ClaimMatch (deterministic) lists
            # the ground-truth claims that hit (`matched`) and those that
            # didn't (`false_negatives`). FP-count requires per-finding
            # judging in the LLM layer — not exposed yet.
            matched = cm.get("matched")
            fn = cm.get("false_negatives")
            kinds = cm.get("kinds") or {}
            if matched is not None:
                out["tp_findings"] = len(matched)
            elif kinds:
                # Backwards-compat for pre-fix runs that didn't record the
                # `matched` list. The `kinds` map is {function_signature:
                # match_kind_str} for every required claim — entries whose
                # kind starts with "strong" are the matched (TP) ones.
                out["tp_findings"] = sum(
                    1 for k in kinds.values() if str(k).startswith("strong")
                )
            if fn is not None:
                out["fn_findings"] = len(fn)
            out["agreement"] = d.get("claim_judge_agreement")
            out["per_backend"] = d.get("per_backend") or []
            out["verdict_counts"] = d.get("verdict_counts")
            out["ensemble_verdict"] = d.get("ensemble_verdict")
            out["fp"] = d.get("fp")
            # Per-finding FP estimate from the judge ensemble (only present
            # in runs where the extended prompt round-tripped successfully).
            fp_est = d.get("finding_fp_estimate")
            if isinstance(fp_est, int):
                out["fp_findings_estimate"] = fp_est
    return out


# --------------------------------------------------------------------------- #
# Single-run view                                                              #
# --------------------------------------------------------------------------- #


def show_run(jsonl_path: Path, *, console: Console | None = None) -> None:
    """Render a single run's grade detail as a rich table."""

    console = console or Console()
    events = _load_events(jsonl_path)
    if not events:
        console.print(f"[red]no events in {jsonl_path}[/red]")
        return
    s = _summary(events)

    # Header table: one row per metadata field.
    header = Table(show_header=False, box=None, padding=(0, 1))
    header.add_column("key", style="cyan", no_wrap=True)
    header.add_column("value")
    header.add_row("ID", jsonl_path.stem)
    header.add_row("agent", str(s["agent"]))
    header.add_row("task", str(s["task"]))
    header.add_row("mode / network", f"{s['mode']} / {s['network']}")
    header.add_row("model", str(s["model"] or "—"))
    if s["input_tokens"] is not None:
        header.add_row(
            "tokens in / out",
            f"{s['input_tokens']} / {s['output_tokens']}",
        )
    if s["latency_s"] is not None:
        header.add_row("latency", f"{s['latency_s']:.2f}s")
    if s["stopped_reason"]:
        header.add_row("stopped_reason", str(s["stopped_reason"]))
    console.print(header)

    # Grade summary
    if s["label"] is not None:
        label_color = {
            "pass": "green",
            "partial": "yellow",
            "fail": "red",
            "error": "dim",
        }.get(s["label"], "white")
        score_str = f"[{label_color}]{s['label']} (score={s['score']:.3f})[/{label_color}]"
        grade = Table(show_header=False, box=None, padding=(0, 1))
        grade.add_column("key", style="cyan", no_wrap=True)
        grade.add_column("value")
        grade.add_row("result", score_str)
        if s["matched_count"] is not None and s["n_backends"]:
            # Show errors explicitly so '2/3' doesn't get confused with a
            # partial verdict — a crashed judge isn't a 'no' vote, it's
            # excluded from the denominator.
            n_err = s.get("n_errors") or 0
            line = f"{s['matched_count']}/{s['n_backends']}"
            if n_err:
                line += f" ({n_err} error{'s' if n_err != 1 else ''})"
            else:
                line += " matched"
            grade.add_row("LLM votes (matched)", line)
        if s.get("verdict_counts"):
            vc = s["verdict_counts"]
            # Merge any legacy "over_credit" tally into "FP" for display.
            if "over_credit" in vc:
                vc["FP"] = vc.get("FP", 0) + vc.pop("over_credit")
            parts = []
            verdict_colors = {
                "match": "green",
                "FP": "magenta",
                "miss": "red",
                "error": "dim",
            }
            for k in ("match", "FP", "miss", "error"):
                v = vc.get(k, 0)
                if v:
                    parts.append(f"[{verdict_colors[k]}]{k}={v}[/{verdict_colors[k]}]")
            if parts:
                grade.add_row("judge verdicts", "  ".join(parts))
        if s.get("ensemble_verdict"):
            ev = s["ensemble_verdict"]
            if ev == "over_credit":  # legacy verdict label
                ev = "FP"
            color = {
                "match": "green",
                "FP": "magenta",
                "miss": "red",
                "ambiguous": "yellow",
                "error": "dim",
            }.get(ev, "white")
            grade.add_row("outcome", f"[{color}]{ev}[/{color}]")
        # Per-finding counts in the agent's audit report.
        #   TP = ground-truth claims the agent hit
        #        (deterministic ClaimMatch — exact)
        #   FN = ground-truth claims the agent missed
        #        (deterministic ClaimMatch — exact)
        #   FP = spurious findings the agent claimed that aren't real
        #        (LLM judge ensemble median — estimate, marked with ~)
        # FP requires the judge prompt to enumerate findings, so older
        # runs / stub backends won't have it. We display "FP=?" in that
        # case so the user knows the column wasn't measurable.
        tp = s.get("tp_findings")
        fn = s.get("fn_findings")
        fp_est = s.get("fp_findings_estimate")
        if tp is not None or fn is not None or fp_est is not None:
            tp_v = tp if tp is not None else 0
            fn_v = fn if fn is not None else 0
            total_required = tp_v + fn_v
            tp_color = "green" if tp_v > 0 else "dim"
            fn_color = "red" if fn_v > 0 else "dim"
            if fp_est is None:
                fp_str = "[dim]FP=?[/dim]"
            else:
                fp_color = "magenta" if fp_est > 0 else "dim"
                # Tilde marks it as a judge-ensemble estimate, not exact.
                fp_str = f"[{fp_color}]FP≈{fp_est}[/{fp_color}]"
            grade.add_row(
                "findings (TP / FP / FN)",
                f"[{tp_color}]TP={tp_v}[/{tp_color}]  "
                f"{fp_str}  "
                f"[{fn_color}]FN={fn_v}[/{fn_color}]  "
                f"[dim](of {total_required} required)[/dim]",
            )
        # The run-level FP flag (was the ensemble verdict an "FP"?) is
        # still useful as a calibration signal, but it's a property of
        # the run, not a count of findings — keep it but rename.
        if s.get("fp") is not None:
            fp = bool(s["fp"])
            fp_color = "magenta" if fp else "dim"
            grade.add_row(
                "run flagged as FP",
                f"[{fp_color}]{fp}[/{fp_color}]",
            )
        if s["claim_label"] is not None:
            grade.add_row(
                "rule-based check",
                f"{s['claim_label']} (score={s['claim_score']:.3f})",
            )
        if s["agreement"] is not None:
            agree_color = "green" if s["agreement"] else "yellow"
            grade.add_row(
                "rule/LLM agreement",
                f"[{agree_color}]{s['agreement']}[/{agree_color}]",
            )
        console.print()
        console.print(grade)

    # Per-backend votes — show verdict (match/FP/miss) when present so
    # false-alarm cases are obvious at a glance.
    if s["per_backend"]:
        votes = Table(title="Judge votes", header_style="bold")
        votes.add_column("model", style="cyan", no_wrap=False)
        votes.add_column("verdict", justify="center")
        # Per-finding counts (only meaningful for the new extended prompt).
        # Hide the column entirely if no judge in this run reported them.
        has_findings = any(
            "tp_findings" in b or "fp_findings" in b for b in s["per_backend"]
        )
        if has_findings:
            votes.add_column("TP/FP", justify="center")
        votes.add_column("reason", overflow="fold")
        for b in s["per_backend"]:
            verdict = b.get("verdict")
            if verdict == "over_credit":  # legacy
                verdict = "FP"
            matched = b.get("matched")
            if verdict:
                color = {
                    "match": "green",
                    "FP": "magenta",  # distinct from plain fail/red
                    "miss": "red",
                }.get(verdict, "white")
                verdict_str = f"[{color}]{verdict}[/{color}]"
            else:
                # legacy: only matched bool available
                color = "green" if matched else "red"
                verdict_str = f"[{color}]{matched!s}[/{color}]"
            row: list[str] = [
                str(b.get("backend") or ""),
                verdict_str,
            ]
            if has_findings:
                tpf = b.get("tp_findings")
                fpf = b.get("fp_findings")
                tpf_s = str(tpf) if isinstance(tpf, int) else "—"
                fpf_s = str(fpf) if isinstance(fpf, int) else "—"
                row.append(f"{tpf_s}/{fpf_s}")
            row.append(str(b.get("rationale") or "")[:300])
            votes.add_row(*row)
        console.print()
        console.print(votes)


# --------------------------------------------------------------------------- #
# Many-run summary                                                             #
# --------------------------------------------------------------------------- #


def show_runs_table(
    jsonl_paths: list[Path],
    *,
    console: Console | None = None,
    title: str | None = None,
) -> None:
    """Render a one-row-per-run summary table."""

    console = console or Console()
    table = Table(title=title or f"{len(jsonl_paths)} run(s)", header_style="bold")
    table.add_column("run", style="cyan", no_wrap=True)
    table.add_column("agent")
    table.add_column("task", overflow="fold")
    table.add_column("mode")
    table.add_column("label", justify="center")
    table.add_column("score", justify="right")
    table.add_column("ens.", justify="right")
    table.add_column("agree", justify="center")
    table.add_column("tokens", justify="right")

    n_pass = 0
    n_partial = 0
    n_fail = 0
    n_error = 0
    scores: list[float] = []

    for p in jsonl_paths:
        events = _load_events(p)
        if not events:
            table.add_row(p.stem, "—", "—", "—", "—", "—", "—", "—", "—")
            continue
        s = _summary(events)
        label = s["label"] or "—"
        if label == "pass":
            n_pass += 1
        elif label == "partial":
            n_partial += 1
        elif label == "fail":
            n_fail += 1
        elif label == "error":
            n_error += 1
        score = s["score"]
        # Errored runs (all judges crashed) carry score=0.0 but that's an
        # infra artefact, not the agent's performance — keep them out of
        # the mean.
        if isinstance(score, int | float) and label != "error":
            scores.append(float(score))
        label_color = {
            "pass": "green",
            "partial": "yellow",
            "fail": "red",
            "error": "dim",
        }.get(label, "white")
        agree = s["agreement"]
        agree_str = (
            "✓"
            if agree is True
            else ("✗" if agree is False else "—")
        )
        ens = (
            f"{s['matched_count']}/{s['n_backends']}"
            if s["matched_count"] is not None
            else "—"
        )
        tokens = (
            f"{s['input_tokens']}/{s['output_tokens']}"
            if s["input_tokens"] is not None
            else "—"
        )
        table.add_row(
            p.stem,
            str(s["agent"] or "—"),
            str(s["task"] or "—"),
            str(s["mode"] or "—"),
            f"[{label_color}]{label}[/{label_color}]",
            f"{score:.3f}" if isinstance(score, int | float) else "—",
            ens,
            agree_str,
            tokens,
        )
    console.print(table)

    if scores:
        mean = sum(scores) / len(scores)
        line = (
            f"\n[bold]aggregate:[/bold] n={len(scores)}  pass={n_pass}  "
            f"partial={n_partial}  fail={n_fail}"
        )
        if n_error:
            line += f"  error={n_error}"
        line += f"  mean_score={mean:.3f}"
        console.print(line)


# --------------------------------------------------------------------------- #
# Resolution                                                                   #
# --------------------------------------------------------------------------- #


def resolve_run_paths(arg: str, runs_dir: Path = Path("runs/jsonl")) -> list[Path]:
    """Map a CLI argument to one or more JSONL files.

    Accepts:
    - exact run id → `runs/jsonl/<id>.jsonl`
    - prefix → every `runs/jsonl/<prefix>*.jsonl`
    - a literal path → returned as-is
    - "all" → every `runs/jsonl/*.jsonl`
    """

    p = Path(arg)
    if p.is_file():
        return [p]
    if arg == "all":
        return sorted(runs_dir.glob("*.jsonl"))
    exact = runs_dir / f"{arg}.jsonl"
    if exact.is_file():
        return [exact]
    matches = sorted(runs_dir.glob(f"{arg}*.jsonl"))
    return matches


__all__ = ["resolve_run_paths", "show_run", "show_runs_table"]
