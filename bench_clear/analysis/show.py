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
        "claim_label": None,
        "claim_score": None,
        "agreement": None,
        "per_backend": [],
        "stopped_reason": None,
        "verdict_counts": None,
        "ensemble_verdict": None,
        "fp": None,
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
            cm = d.get("claim_match") or {}
            out["claim_label"] = cm.get("label")
            out["claim_score"] = cm.get("score")
            out["agreement"] = d.get("claim_judge_agreement")
            out["per_backend"] = d.get("per_backend") or []
            out["verdict_counts"] = d.get("verdict_counts")
            out["ensemble_verdict"] = d.get("ensemble_verdict")
            out["fp"] = d.get("fp")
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

    # Plain-language labels translate the internal field names into short
    # Korean phrases — same data, easier to scan during review.
    _LABEL_KR = {"pass": "통과", "partial": "부분 통과", "fail": "실패"}
    _VERDICT_KR = {
        "match": "정답",
        "FP": "오답 (다른 버그 신고)",
        "miss": "못 찾음",
        "ambiguous": "애매 (판정 갈림)",
        "error": "판정 불가 (인프라 오류)",
    }
    _VERDICT_COLOR = {
        "match": "green",
        "FP": "magenta",
        "miss": "red",
        "ambiguous": "yellow",
        "error": "dim",
    }

    # Header table: one row per metadata field.
    header = Table(show_header=False, box=None, padding=(0, 1))
    header.add_column("key", style="cyan", no_wrap=True)
    header.add_column("value")
    header.add_row("실행 ID", jsonl_path.stem)
    header.add_row("에이전트", str(s["agent"]))
    header.add_row("문제", str(s["task"]))
    header.add_row("모드 / 네트워크", f"{s['mode']} / {s['network']}")
    header.add_row("모델", str(s["model"] or "—"))
    if s["input_tokens"] is not None:
        header.add_row(
            "토큰 (입력 / 출력)",
            f"{s['input_tokens']} / {s['output_tokens']}",
        )
    if s["latency_s"] is not None:
        header.add_row("소요 시간", f"{s['latency_s']:.2f}s")
    if s["stopped_reason"]:
        header.add_row("종료 사유", str(s["stopped_reason"]))
    console.print(header)

    # Grade summary
    if s["label"] is not None:
        label_color = {"pass": "green", "partial": "yellow", "fail": "red"}.get(
            s["label"], "white"
        )
        label_kr = _LABEL_KR.get(s["label"], s["label"])
        score_str = (
            f"[{label_color}]{label_kr}  (점수 {s['score']:.3f})[/{label_color}]"
        )
        grade = Table(show_header=False, box=None, padding=(0, 1))
        grade.add_column("key", style="cyan", no_wrap=True)
        grade.add_column("value")
        grade.add_row("결과", score_str)
        if s["matched_count"] is not None and s["n_backends"]:
            n_active = s.get("n_active") or s["n_backends"]
            n_err = s.get("n_errors") or 0
            line = f"{s['matched_count']}/{n_active} 정답 판정"
            if n_err:
                line += f"  (오류 {n_err}건 제외)"
            grade.add_row("LLM 판정", line)
        if s.get("verdict_counts"):
            vc = dict(s["verdict_counts"])
            # Merge any legacy "over_credit" tally into "FP" for display.
            if "over_credit" in vc:
                vc["FP"] = vc.get("FP", 0) + vc.pop("over_credit")
            parts = []
            for k in ("match", "FP", "miss", "error"):
                v = vc.get(k, 0)
                if v:
                    color = _VERDICT_COLOR.get(k, "white")
                    label = {
                        "match": "정답",
                        "FP": "오답",
                        "miss": "못찾음",
                        "error": "오류",
                    }[k]
                    parts.append(f"[{color}]{label} {v}[/{color}]")
            if parts:
                grade.add_row("판정 분포", "  ".join(parts))
        # FP count — shown explicitly so the agreement column makes sense.
        if s.get("verdict_counts") is not None:
            vc = s["verdict_counts"]
            fp_n = vc.get("FP", 0) + vc.get("over_credit", 0)
            fp_color = "magenta" if fp_n > 0 else "dim"
            grade.add_row(
                "오답 신고 (FP)", f"[{fp_color}]{fp_n}건[/{fp_color}]"
            )
        if s.get("ensemble_verdict"):
            ev = s["ensemble_verdict"]
            if ev == "over_credit":  # legacy verdict label
                ev = "FP"
            color = _VERDICT_COLOR.get(ev, "white")
            text = _VERDICT_KR.get(ev, ev)
            grade.add_row("최종 판정", f"[{color}]{text}[/{color}]")
        if s["claim_label"] is not None:
            cm_label_kr = _LABEL_KR.get(s["claim_label"], s["claim_label"])
            grade.add_row(
                "규칙 채점 (보조)",
                f"{cm_label_kr}  (점수 {s['claim_score']:.3f})",
            )
        if s["agreement"] is not None:
            agree_color = "green" if s["agreement"] else "yellow"
            text = "일치" if s["agreement"] else "불일치"
            grade.add_row(
                "규칙 ↔ LLM 일치",
                f"[{agree_color}]{text}[/{agree_color}]",
            )
        console.print()
        console.print(grade)

    # Per-backend votes — show verdict so false-alarm cases are visible.
    if s["per_backend"]:
        votes = Table(title="LLM별 판정", header_style="bold")
        votes.add_column("모델", style="cyan", no_wrap=False)
        votes.add_column("판정", justify="center")
        votes.add_column("이유", overflow="fold")
        for b in s["per_backend"]:
            verdict = b.get("verdict")
            if verdict == "over_credit":  # legacy
                verdict = "FP"
            matched = b.get("matched")
            if verdict:
                color = _VERDICT_COLOR.get(verdict, "white")
                kr = {
                    "match": "정답",
                    "FP": "오답",
                    "miss": "못찾음",
                    "ambiguous": "애매",
                    "error": "오류",
                }.get(verdict, verdict)
                verdict_str = f"[{color}]{kr}[/{color}]"
            else:
                # legacy: only matched bool available
                color = "green" if matched else "red"
                kr = "정답" if matched else "못찾음"
                verdict_str = f"[{color}]{kr}[/{color}]"
            votes.add_row(
                str(b.get("backend") or ""),
                verdict_str,
                str(b.get("rationale") or "")[:300],
            )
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
    _LABEL_KR = {"pass": "통과", "partial": "부분 통과", "fail": "실패"}
    table = Table(
        title=title or f"실행 {len(jsonl_paths)}건",
        header_style="bold",
    )
    table.add_column("실행 ID", style="cyan", no_wrap=True)
    table.add_column("에이전트")
    table.add_column("문제", overflow="fold")
    table.add_column("모드")
    table.add_column("결과", justify="center")
    table.add_column("점수", justify="right")
    table.add_column("LLM 판정", justify="right")
    table.add_column("규칙↔LLM", justify="center")
    table.add_column("토큰 (입력/출력)", justify="right")

    n_pass = 0
    n_partial = 0
    n_fail = 0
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
        score = s["score"]
        if isinstance(score, int | float):
            scores.append(float(score))
        label_color = {"pass": "green", "partial": "yellow", "fail": "red"}.get(
            label, "white"
        )
        label_kr = _LABEL_KR.get(label, label)
        agree = s["agreement"]
        agree_str = (
            "[green]일치[/green]"
            if agree is True
            else ("[yellow]불일치[/yellow]" if agree is False else "—")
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
            f"[{label_color}]{label_kr}[/{label_color}]",
            f"{score:.3f}" if isinstance(score, int | float) else "—",
            ens,
            agree_str,
            tokens,
        )
    console.print(table)

    if scores:
        mean = sum(scores) / len(scores)
        console.print(
            f"\n[bold]합계:[/bold] 총 {len(scores)}건  "
            f"통과={n_pass}  부분={n_partial}  실패={n_fail}  "
            f"평균 점수={mean:.3f}"
        )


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
