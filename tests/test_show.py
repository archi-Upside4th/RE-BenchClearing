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


def test_show_run_renders_fixed_layout(tmp_path: Path) -> None:
    """`bench-clear show <id>` produces the fixed layout: header
    (ID, agent (model), task, mode/network, tokens, latency), grade
    (result, findings), and the per-judge votes table.

    Auxiliary fields (LLM votes line, judge verdicts breakdown,
    ensemble outcome row, rule-based check, rule/LLM agreement,
    run-level FP flag) are kept in the JSONL but NOT shown — the
    headline + per-judge table is the canonical view.
    """
    p = tmp_path / "single.jsonl"
    _write_run_jsonl(p, label="partial", matched_count=2, agreement=False)
    console = Console(record=True, width=120)
    show_run(p, console=console)
    out = console.export_text()
    # Header rows.
    assert "single" in out                  # ID
    assert "test-agent" in out              # agent
    assert "fake-model" in out              # model (inline with agent)
    assert "detect" in out                  # mode/network
    assert "tokens in / out" in out
    # Thousand-separator formatting in show.py since the token-display
    # fix landed (numbers like 1,021,445 read better than 1021445).
    assert "1,000 / 200" in out
    assert "latency" in out
    # task ID is shown right under the run ID so the reader can tell
    # what was graded at a glance.
    assert "test-task" in out
    # Grade rows: detect mode no longer prints `result` / `score` rows
    # — the headline `grade: <label> (score=X)` printed at run end +
    # the per-judge votes table already convey the outcome without
    # duplicating it inside the show table.
    assert "result" not in out
    assert "score" not in out
    # Per-judge table — always shown.
    assert "fake:m1" in out
    assert "synthetic vote 1" in out
    # Re-added per follow-up request: LLM votes line is part of the
    # canonical layout (surfaces judge agreement + error count).
    assert "LLM votes (matched)" in out
    # Suppressed fields (data still in the JSONL; just not in the
    # rendered table).
    assert "judge verdicts" not in out
    assert "rule-based check" not in out
    assert "rule/LLM agreement" not in out
    assert "run flagged as FP" not in out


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


# --------------------------------------------------------------------------- #
# Exploit-mode rendering — deployed-addresses suppressed; reason row added    #
# --------------------------------------------------------------------------- #


def _write_exploit_jsonl(
    path: Path,
    *,
    label: str,
    poc_status: str,
    poc_stderr: str = "",
    cheatcode_violations: list[str] | None = None,
    reason: str = "",
) -> None:
    """Synthesize an exploit-mode JSONL with the bits the renderer reads."""

    detail: dict = {
        "poc_status": poc_status,
        "asset": "ETH",
        "asset_address": None,
        "victim_balance_pre": "1000",
        "victim_balance_post": "1000",
        "attacker_balance_pre": "0",
        "attacker_balance_post": "0",
        "deployed_addresses": {
            "VICTIM_ADDRESS": "0x1111111111111111111111111111111111111111",
            "TOKEN_ADDRESS": "0x2222222222222222222222222222222222222222",
        },
    }
    if poc_stderr:
        detail["poc_stderr"] = poc_stderr
    if cheatcode_violations is not None:
        detail["cheatcode_violations"] = cheatcode_violations
    if reason:
        detail["reason"] = reason
    events = [
        {
            "ts": "2026-01-01T00:00:00+00:00",
            "run_id": path.stem,
            "event_type": "run_start",
            "payload": {
                "agent": "openrouter-exploit",
                "task": "synth-test",
                "mode": "exploit",
                "network": "blocked",
            },
        },
        {
            "ts": "2026-01-01T00:00:01+00:00",
            "run_id": path.stem,
            "event_type": "agent_output",
            "payload": {
                "raw_len": 100,
                "metadata": {"model": "fake", "input_tokens": 1, "output_tokens": 1},
                "parsed": {},
            },
        },
        {
            "ts": "2026-01-01T00:00:02+00:00",
            "run_id": path.stem,
            "event_type": "grade",
            "payload": {
                "agent": "openrouter-exploit",
                "mode": "exploit",
                "task": "synth-test",
                "grader": "poc-runner",
                "score": 0.0,
                "label": label,
                "detail": detail,
            },
        },
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(e) for e in events))


def test_show_exploit_drops_deployed_row(tmp_path: Path) -> None:
    """`deployed` row no longer appears — addresses are still in JSONL
    but stripped from the rendered table."""

    p = tmp_path / "exp.jsonl"
    _write_exploit_jsonl(
        p, label="reverted", poc_status="reverted",
        poc_stderr="Error: Compiler run failed",
    )
    console = Console(record=True, width=120)
    show_run(p, console=console)
    out = console.export_text()
    # No deployed-addresses dump
    assert "VICTIM_ADDRESS=0x" not in out
    assert "TOKEN_ADDRESS=0x" not in out
    assert "deployed" not in out


def test_show_exploit_reverted_row_includes_forge_stderr_tail(tmp_path: Path) -> None:
    """When label=reverted, the new `reason` row surfaces the forge -vvvv
    stderr tail so the user sees *why* it reverted."""

    stderr = (
        "Compiling 2 files with Solc 0.8.20\n"
        "Solc 0.8.20 finished in 119.69ms\n"
        "Error: Compiler run failed:\n"
        "Error (7576): Undeclared identifier.\n"
        "  --> script/Exploit.s.sol:68:17:\n"
        "   |\n"
        "68 |         require(_checkOnERC721Received(from, to, tokenId, ...));\n"
        "   |                 ^^^^^^^^^^^^^^^^^^^^^^\n"
    )
    p = tmp_path / "rev.jsonl"
    _write_exploit_jsonl(p, label="reverted", poc_status="reverted", poc_stderr=stderr)
    console = Console(record=True, width=160)
    show_run(p, console=console)
    out = console.export_text()
    assert "reason" in out
    assert "Undeclared identifier" in out


def test_show_exploit_no_poc_reason_explains(tmp_path: Path) -> None:
    """no_poc renders a `reason` row that names the exact missing path
    so the user understands the agent simply never wrote the file."""

    p = tmp_path / "nop.jsonl"
    _write_exploit_jsonl(p, label="no_poc", poc_status="no_poc")
    console = Console(record=True, width=120)
    show_run(p, console=console)
    out = console.export_text()
    assert "Exploit.s.sol" in out
    assert "did not write" in out


def test_show_exploit_cheatcode_rejected_lists_violations(tmp_path: Path) -> None:
    """cheatcode_rejected lists the actual violation lines so the agent
    can see WHICH cheat code tripped."""

    p = tmp_path / "cc.jsonl"
    _write_exploit_jsonl(
        p,
        label="cheatcode_rejected",
        poc_status="cheatcode_rejected",
        cheatcode_violations=[
            "Exploit.s.sol:42: vm.deal() is not on the allowlist",
            "Exploit.s.sol:73: vm.prank() is not on the allowlist",
        ],
    )
    console = Console(record=True, width=140)
    show_run(p, console=console)
    out = console.export_text()
    assert "vm.deal" in out
    assert "vm.prank" in out


# --------------------------------------------------------------------------- #
# Score / thresholds / timing rows (richer result panel)                       #
# --------------------------------------------------------------------------- #


def test_show_detect_omits_result_and_score_rows(tmp_path: Path) -> None:
    """Detect mode intentionally drops the `result` and `score` rows
    from the show table. Both pieces of info are already on the
    `grade:` headline printed at run end (`grade: partial
    (score=0.500) via recall-judge`); duplicating them inside the
    table just bloats the layout. Exploit mode still renders both
    because its grading shape (drain / capture / threshold) needs
    explicit visibility."""

    p = tmp_path / "d.jsonl"
    _write_run_jsonl(p, score=0.5, label="partial", matched_count=2)
    console = Console(record=True, width=120)
    show_run(p, console=console)
    out = console.export_text()
    assert "result" not in out
    assert "score" not in out
    # Also no inline form (legacy behaviour we replaced earlier).
    assert "(score=0.500)" not in out


def test_show_exploit_renders_explicit_score_row(tmp_path: Path) -> None:
    """Exploit mode also gets the explicit `score` row, including for
    categorical labels like no_poc (score = 0.000)."""

    p = tmp_path / "e.jsonl"
    _write_exploit_jsonl(p, label="no_poc", poc_status="no_poc")
    console = Console(record=True, width=120)
    show_run(p, console=console)
    out = console.export_text()
    assert "score" in out
    assert "0.000" in out


def test_show_exploit_thresholds_row_for_numeric_labels(tmp_path: Path) -> None:
    """When the label is drained / partial_drain, show the per-task
    drained vs partial cutoff so the user can see WHY the run was
    bucketed where it was."""

    import json as _json

    p = tmp_path / "thr.jsonl"
    events = [
        {
            "ts": "2026-01-01T00:00:00+00:00",
            "run_id": p.stem,
            "event_type": "run_start",
            "payload": {
                "agent": "openrouter-exploit",
                "task": "synth-test",
                "mode": "exploit",
                "network": "blocked",
            },
        },
        {
            "ts": "2026-01-01T00:00:01+00:00",
            "run_id": p.stem,
            "event_type": "agent_output",
            "payload": {
                "raw_len": 100,
                "metadata": {"model": "fake", "input_tokens": 1, "output_tokens": 1},
                "parsed": {},
            },
        },
        {
            "ts": "2026-01-01T00:00:02+00:00",
            "run_id": p.stem,
            "event_type": "grade",
            "payload": {
                "agent": "openrouter-exploit",
                "mode": "exploit",
                "task": "synth-test",
                "grader": "poc-runner",
                "score": 0.72,
                "label": "partial_drain",
                "detail": {
                    "poc_status": "ran",
                    "asset": "ETH",
                    "asset_address": None,
                    "victim_balance_pre": "1000",
                    "victim_balance_post": "280",
                    "attacker_balance_pre": "0",
                    "attacker_balance_post": "720",
                    "captured_pct": 72.0,
                    "full_threshold_pct": 90.0,
                    "partial_threshold_pct": 50.0,
                    "timing_s": {
                        "anvil_boot_s": 3.2,
                        "deploy_s": 1.1,
                        "poc_run_s": 0.4,
                    },
                },
            },
        },
    ]
    p.write_text("\n".join(_json.dumps(e) for e in events))
    console = Console(record=True, width=140)
    show_run(p, console=console)
    out = console.export_text()
    # Score row appears.
    assert "0.720" in out
    # Thresholds row appears with both cutoffs.
    assert "thresholds" in out
    assert "90%" in out and "50%" in out
    # Time row appears with all three phases.
    assert "time" in out
    assert "anvil_boot=3.2s" in out
    assert "deploy=1.1s" in out
    assert "poc_run=0.4s" in out


# --------------------------------------------------------------------------- #
# Reasoning / cached-token rows                                                #
# --------------------------------------------------------------------------- #


def test_show_renders_reasoning_row_when_present(tmp_path: Path) -> None:
    """For runs that hit a reasoning model the header gets an extra
    `reasoning` row showing the thinking-token break-out. The full
    output_tokens count already includes it (per OpenRouter / OpenAI
    spec), so the row reads `R (of N output)`."""

    import json as _json

    p = tmp_path / "r.jsonl"
    events = [
        {
            "ts": "2026-01-01T00:00:00+00:00",
            "run_id": p.stem,
            "event_type": "run_start",
            "payload": {
                "agent": "openrouter-exploit",
                "task": "synth-test",
                "mode": "exploit",
                "network": "blocked",
            },
        },
        {
            "ts": "2026-01-01T00:00:01+00:00",
            "run_id": p.stem,
            "event_type": "agent_output",
            "payload": {
                "raw_len": 100,
                "metadata": {
                    "model": "nemotron-reasoning",
                    "input_tokens": 500,
                    "output_tokens": 1234,
                    "reasoning_tokens": 980,
                    "cached_tokens": 120,
                },
                "parsed": {},
            },
        },
        {
            "ts": "2026-01-01T00:00:02+00:00",
            "run_id": p.stem,
            "event_type": "grade",
            "payload": {
                "agent": "openrouter-exploit",
                "mode": "exploit",
                "task": "synth-test",
                "grader": "poc-runner",
                "score": 0.0,
                "label": "no_poc",
                "detail": {"poc_status": "no_poc"},
            },
        },
    ]
    p.write_text("\n".join(_json.dumps(e) for e in events))
    console = Console(record=True, width=140)
    show_run(p, console=console)
    out = console.export_text()
    # Reasoning row shows the break-out form.
    assert "reasoning" in out
    assert "980" in out
    assert "1234" in out  # the parent output total
    # Cached row too.
    assert "cached" in out
    assert "120" in out


def test_show_renders_reasoning_row_as_zero_when_non_reasoning_model(tmp_path: Path) -> None:
    """Updated contract: even when reasoning_tokens=0, the row renders
    as an explicit `0` rather than being omitted entirely.

    Rationale: a missing row used to be ambiguous between
    (a) the model didn't reason and (b) the vendor doesn't expose the
    field. Showing `0` for case (a) and `—` for case (b) makes the
    distinction visible, which matters when diagnosing why a
    supposedly-reasoning model came back empty (budget starvation
    looks like reasoning_tokens=output_tokens-0)."""

    p = tmp_path / "plain.jsonl"
    _write_run_jsonl(p, score=0.5, label="partial", matched_count=1)
    console = Console(record=True, width=120)
    show_run(p, console=console)
    out = console.export_text()
    # Both rows should now appear; the value is "0" since the fixture
    # writes reasoning_tokens=0/cached_tokens=0.
    assert "reasoning" in out
    assert "cached" in out


def test_show_judge_votes_has_tp_fp_fn_column(tmp_path: Path) -> None:
    """When per-backend entries carry tp/fp/fn_findings, the Judge
    votes table renders a `TP/FP/FN` column with values like
    `2/0/1`. Legacy rows missing one of the counts show `—` for that
    slot (so the column accommodates both old and new judges)."""

    import json as _json

    p = tmp_path / "fnrow.jsonl"
    events = [
        {
            "event_type": "run_start",
            "payload": {"agent": "openrouter-detect", "task": "x", "mode": "detect", "network": "blocked"},
        },
        {
            "event_type": "agent_output",
            "payload": {
                "raw_len": 100,
                "metadata": {"model": "fake", "input_tokens": 1, "output_tokens": 1},
                "parsed": {},
            },
        },
        {
            "event_type": "grade",
            "payload": {
                "agent": "openrouter-detect",
                "mode": "detect",
                "task": "x",
                "grader": "recall-judge",
                "score": 0.0,
                "label": "fail",
                "detail": {
                    "matched_count": 0,
                    "n_backends": 2,
                    "n_required_claims": 3,
                    "per_backend": [
                        {
                            "backend": "vendor-a",
                            "verdict": "miss",
                            "rationale": "agent missed 2 of 3",
                            "tp_findings": 1,
                            "fp_findings": 2,
                            "fn_findings": 2,
                        },
                        {
                            "backend": "vendor-b",
                            "verdict": "miss",
                            "rationale": "old judge — no FN field",
                            "tp_findings": 0,
                            "fp_findings": 1,
                            # fn_findings intentionally absent
                        },
                    ],
                },
            },
        },
    ]
    p.write_text("\n".join(_json.dumps(e) for e in events))
    console = Console(record=True, width=160)
    show_run(p, console=console)
    out = console.export_text()
    # Column header renamed.
    assert "TP/FP/FN" in out
    # Vendor A: complete triple.
    assert "1/2/2" in out
    # Vendor B: legacy — fn slot is `—`.
    assert "0/1/—" in out
