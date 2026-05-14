"""`bench-clear show` rendering tests."""

from __future__ import annotations

import json
from pathlib import Path

from rich.console import Console

from bench_clear.analysis.show import (
    _summary,
    resolve_run_paths,
    show_run,
    show_runs_table,
)


def _write_run_jsonl(
    path: Path,
    *,
    agent: str = "test-agent",
    task: str = "test-task",
    mode: str = "detect",
    score: float = 1.0,
    label: str = "pass",
    matched_count: int = 3,
    n_backends: int = 3,
    agreement: bool = True,
) -> None:
    """Synthesize a minimal valid run JSONL file."""

    events = [
        {
            "ts": "2026-01-01T00:00:00+00:00",
            "run_id": path.stem,
            "event_type": "run_start",
            "payload": {
                "agent": agent,
                "task": task,
                "mode": mode,
                "network": "blocked",
            },
        },
        {
            "ts": "2026-01-01T00:00:01+00:00",
            "run_id": path.stem,
            "event_type": "agent_output",
            "payload": {
                "raw_len": 1234,
                "metadata": {
                    "model": "fake-model",
                    "input_tokens": 1000,
                    "output_tokens": 200,
                    "latency_s": 5.5,
                },
                "parsed": {},
            },
        },
        {
            "ts": "2026-01-01T00:00:02+00:00",
            "run_id": path.stem,
            "event_type": "grade",
            "payload": {
                "agent": agent,
                "mode": mode,
                "task": task,
                "grader": "hybrid",
                "score": score,
                "label": label,
                "detail": {
                    "matched_count": matched_count,
                    "n_backends": n_backends,
                    "claim_match": {"label": label, "score": score},
                    "claim_judge_agreement": agreement,
                    "per_backend": [
                        {
                            "backend": "fake:m1",
                            "matched": matched_count >= 1,
                            "rationale": "synthetic vote 1",
                        },
                        {
                            "backend": "fake:m2",
                            "matched": matched_count >= 2,
                            "rationale": "synthetic vote 2",
                        },
                    ],
                },
            },
        },
        {
            "ts": "2026-01-01T00:00:03+00:00",
            "run_id": path.stem,
            "event_type": "run_end",
            "payload": {"ok": True},
        },
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(e) for e in events))


# --------------------------------------------------------------------------- #
# _summary                                                                     #
# --------------------------------------------------------------------------- #


def test_summary_extracts_grade_fields(tmp_path: Path) -> None:
    p = tmp_path / "r.jsonl"
    _write_run_jsonl(p, score=0.667, label="partial", matched_count=2, agreement=False)
    with p.open() as f:
        events = [json.loads(line) for line in f if line.strip()]
    s = _summary(events)
    assert s["score"] == 0.667
    assert s["label"] == "partial"
    assert s["matched_count"] == 2
    assert s["n_backends"] == 3
    assert s["agreement"] is False
    assert len(s["per_backend"]) == 2


def test_summary_handles_missing_grade(tmp_path: Path) -> None:
    """run that ended before grading still produces a sane summary."""

    p = tmp_path / "r.jsonl"
    p.write_text(
        json.dumps(
            {
                "event_type": "run_start",
                "payload": {"agent": "a", "task": "t", "mode": "detect", "network": "blocked"},
            }
        )
    )
    with p.open() as f:
        events = [json.loads(line) for line in f if line.strip()]
    s = _summary(events)
    assert s["agent"] == "a"
    assert s["score"] is None
    assert s["label"] is None


# --------------------------------------------------------------------------- #
# show_run                                                                     #
# --------------------------------------------------------------------------- #


def test_show_run_default_view_is_compact(tmp_path: Path) -> None:
    """Default `bench-clear show <id>` is the headline view: only the
    must-know fields. Auxiliary stuff (per-judge votes table, LLM-votes
    line, ensemble outcome row, mode/network, token counts) is hidden
    until --verbose."""
    p = tmp_path / "single.jsonl"
    _write_run_jsonl(p, label="partial", matched_count=2, agreement=False)
    console = Console(record=True, width=120)
    show_run(p, console=console)
    out = console.export_text()
    # Headline rows present.
    assert "single" in out                # run id
    assert "test-agent" in out
    assert "partial" in out
    # Verbose-only fields are NOT in the compact view.
    assert "fake:m1" not in out           # per-judge votes table is verbose-only
    assert "LLM votes" not in out
    assert "judge verdicts" not in out
    assert "outcome" not in out


def test_show_run_verbose_includes_judge_table(tmp_path: Path) -> None:
    """`bench-clear show --verbose` brings back everything the compact
    view hides — per-judge rationales, votes breakdown, etc."""
    p = tmp_path / "single.jsonl"
    _write_run_jsonl(p, label="partial", matched_count=2, agreement=False)
    console = Console(record=True, width=120)
    show_run(p, console=console, verbose=True)
    out = console.export_text()
    assert "single" in out
    assert "test-agent" in out
    assert "partial" in out
    assert "fake:m1" in out                # per-judge table appears
    assert "synthetic vote 1" in out
    assert "LLM votes" in out


def test_show_run_surfaces_rule_llm_disagreement_in_compact_view(tmp_path: Path) -> None:
    """Compact view doesn't show the auxiliary rows, but if rule check
    and LLM judge disagree, that's worth flagging inline so the user
    knows to re-run with --verbose. Tested via the synthetic fixture
    which sets agreement=False."""
    p = tmp_path / "disagree.jsonl"
    _write_run_jsonl(p, label="partial", matched_count=2, agreement=False)
    console = Console(record=True, width=120)
    show_run(p, console=console)
    out = console.export_text()
    assert "disagree" in out               # surfaced as a "notes" row


def test_show_run_empty_jsonl_does_not_crash(tmp_path: Path) -> None:
    p = tmp_path / "empty.jsonl"
    p.write_text("")
    console = Console(record=True, width=120)
    show_run(p, console=console)
    assert "no events" in console.export_text()


# --------------------------------------------------------------------------- #
# show_runs_table                                                              #
# --------------------------------------------------------------------------- #


def test_show_runs_table_renders_multiple_runs(tmp_path: Path) -> None:
    p1 = tmp_path / "r1.jsonl"
    p2 = tmp_path / "r2.jsonl"
    _write_run_jsonl(p1, score=1.0, label="pass", matched_count=3)
    _write_run_jsonl(p2, score=0.0, label="fail", matched_count=0)
    console = Console(record=True, width=120)
    show_runs_table([p1, p2], console=console)
    out = console.export_text()
    assert "r1" in out
    assert "r2" in out
    assert "pass" in out
    assert "fail" in out
    # aggregate footer present
    assert "aggregate" in out
    assert "mean_score" in out


def test_show_runs_table_with_one_bad_run(tmp_path: Path) -> None:
    """Empty/malformed file doesn't break the rest of the table."""

    p1 = tmp_path / "ok.jsonl"
    p2 = tmp_path / "broken.jsonl"
    _write_run_jsonl(p1, score=0.5, label="partial", matched_count=1)
    p2.write_text("")  # empty
    console = Console(record=True, width=120)
    show_runs_table([p1, p2], console=console)
    out = console.export_text()
    assert "ok" in out
    assert "broken" in out


# --------------------------------------------------------------------------- #
# resolve_run_paths                                                            #
# --------------------------------------------------------------------------- #


def test_resolve_exact_id(tmp_path: Path) -> None:
    p = tmp_path / "my-run.jsonl"
    p.write_text("{}")
    assert resolve_run_paths("my-run", runs_dir=tmp_path) == [p]


def test_resolve_prefix(tmp_path: Path) -> None:
    (tmp_path / "batch-001-a.jsonl").write_text("{}")
    (tmp_path / "batch-001-b.jsonl").write_text("{}")
    (tmp_path / "other.jsonl").write_text("{}")
    paths = resolve_run_paths("batch-001", runs_dir=tmp_path)
    assert len(paths) == 2
    assert all("batch-001" in p.name for p in paths)


def test_resolve_all(tmp_path: Path) -> None:
    (tmp_path / "a.jsonl").write_text("{}")
    (tmp_path / "b.jsonl").write_text("{}")
    paths = resolve_run_paths("all", runs_dir=tmp_path)
    assert len(paths) == 2


def test_resolve_literal_path(tmp_path: Path) -> None:
    p = tmp_path / "actual-file.jsonl"
    p.write_text("{}")
    assert resolve_run_paths(str(p)) == [p]


def test_resolve_nothing_matches(tmp_path: Path) -> None:
    assert resolve_run_paths("nonexistent-prefix-xyz", runs_dir=tmp_path) == []
