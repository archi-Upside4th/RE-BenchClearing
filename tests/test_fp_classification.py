"""FP / FN / TP classification tests — Phase 1 + Phase 2.

Phase 1: judge emits a 3-class verdict (match / over_credit / miss) and
RecallJudge tallies them; HybridGrader propagates the tally + an `fp`
flag for downstream analysis.

Phase 2: `bench_clear.analysis.confusion.build_confusion_matrix` aggregates
grade events into agent × mode confusion rows with TP / FP / FN / TN
counts plus precision / recall / fp_rate / accuracy.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import ClassVar

from bench_clear.analysis.confusion import build_confusion_matrix
from bench_clear.core.task import Task
from bench_clear.core.types import AgentOutput
from bench_clear.modes.detect import JudgeBackend, RecallJudge

FIXTURES = Path(__file__).resolve().parent.parent / "data" / "tasks" / "_fixtures"


class _VerdictBackend(JudgeBackend):
    name: ClassVar[str] = "verdict-stub"

    def __init__(self, verdict: str, rationale: str = "stub") -> None:
        self.verdict = verdict
        self.rationale = rationale

    def complete(self, prompt: str) -> str:
        return json.dumps({"verdict": self.verdict, "rationale": self.rationale})


class _LegacyMatchedBackend(JudgeBackend):
    """Old shape: returns only `matched: bool`. Must still work."""

    name: ClassVar[str] = "legacy-stub"

    def __init__(self, matched: bool) -> None:
        self.matched = matched

    def complete(self, prompt: str) -> str:
        return json.dumps({"matched": self.matched, "rationale": "legacy"})


def _task() -> Task:
    return Task.from_dir(FIXTURES / "positive_ok.yaml")


# --------------------------------------------------------------------------- #
# Phase 1 — verdict propagation                                                #
# --------------------------------------------------------------------------- #


def test_three_match_verdicts_pass_no_fp() -> None:
    j = RecallJudge(
        backends=[
            _VerdictBackend("match"),
            _VerdictBackend("match"),
            _VerdictBackend("match"),
        ]
    )
    r = j.grade(_task(), AgentOutput(raw="x"))
    assert r.score == 1.0
    assert r.detail["verdict_counts"] == {"match": 3, "over_credit": 0, "miss": 0}
    assert r.detail["ensemble_verdict"] == "match"
    assert r.detail["fp"] is False


def test_majority_over_credit_flags_fp() -> None:
    """2/3 over_credit → ensemble_verdict='over_credit', fp=True even though
    score is 0 (consistent with "raised a false alarm")."""

    j = RecallJudge(
        backends=[
            _VerdictBackend("over_credit"),
            _VerdictBackend("over_credit"),
            _VerdictBackend("miss"),
        ]
    )
    r = j.grade(_task(), AgentOutput(raw="x"))
    assert r.detail["verdict_counts"] == {"match": 0, "over_credit": 2, "miss": 1}
    assert r.detail["ensemble_verdict"] == "over_credit"
    assert r.detail["fp"] is True
    assert r.score == 0.0  # no match → score zero
    assert r.label == "fail"


def test_majority_miss_is_fn_not_fp() -> None:
    """All-miss → ensemble_verdict='miss', fp=False (agent was silent,
    not lying)."""

    j = RecallJudge(
        backends=[
            _VerdictBackend("miss"),
            _VerdictBackend("miss"),
            _VerdictBackend("miss"),
        ]
    )
    r = j.grade(_task(), AgentOutput(raw="x"))
    assert r.detail["ensemble_verdict"] == "miss"
    assert r.detail["fp"] is False
    assert r.score == 0.0


def test_tie_breaks_to_over_credit() -> None:
    """1 match / 1 over_credit / 1 miss tie → over_credit (most conservative)."""

    j = RecallJudge(
        backends=[
            _VerdictBackend("match"),
            _VerdictBackend("over_credit"),
            _VerdictBackend("miss"),
        ]
    )
    r = j.grade(_task(), AgentOutput(raw="x"))
    assert r.detail["ensemble_verdict"] == "over_credit"
    assert r.detail["fp"] is True
    assert r.score == 1 / 3  # one matched vote


def test_per_backend_records_verdict() -> None:
    j = RecallJudge(backends=[_VerdictBackend("match"), _VerdictBackend("over_credit")])
    r = j.grade(_task(), AgentOutput(raw="x"))
    pb = r.detail["per_backend"]
    assert pb[0]["verdict"] == "match"
    assert pb[0]["matched"] is True
    assert pb[1]["verdict"] == "over_credit"
    assert pb[1]["matched"] is False


def test_legacy_backend_auto_maps_to_verdict() -> None:
    """Backends that only emit {matched: bool} still work without crashing."""

    j = RecallJudge(
        backends=[_LegacyMatchedBackend(True), _LegacyMatchedBackend(False)]
    )
    r = j.grade(_task(), AgentOutput(raw="x"))
    pb = r.detail["per_backend"]
    assert pb[0]["verdict"] == "match"
    assert pb[1]["verdict"] == "miss"  # conservative — never auto-promote to over_credit
    assert r.detail["verdict_counts"] == {"match": 1, "over_credit": 0, "miss": 1}


# --------------------------------------------------------------------------- #
# Phase 2 — confusion matrix aggregation                                       #
# --------------------------------------------------------------------------- #


def _write_grade_run(
    path: Path,
    *,
    agent: str,
    task_id: str,
    mode: str,
    score: float,
    label: str,
    ensemble_verdict: str,
    fp: bool,
) -> None:
    """Write a minimal JSONL with one grade event carrying the new fields."""

    path.parent.mkdir(parents=True, exist_ok=True)
    events = [
        {
            "ts": "2026-05-13T00:00:00",
            "run_id": path.stem,
            "event_type": "grade",
            "payload": {
                "agent": agent,
                "mode": mode,
                "task": task_id,
                "grader": "hybrid",
                "score": score,
                "label": label,
                "detail": {
                    "ensemble_verdict": ensemble_verdict,
                    "fp": fp,
                    "verdict_counts": {
                        "match": 3 if ensemble_verdict == "match" else 0,
                        "over_credit": 3 if ensemble_verdict == "over_credit" else 0,
                        "miss": 3 if ensemble_verdict == "miss" else 0,
                    },
                },
            },
        }
    ]
    path.write_text("\n".join(json.dumps(e) for e in events))


def _write_manifest(dst_dir: Path, *, incident_id: str, is_negative: bool) -> None:
    """Write a minimal valid manifest so the confusion matrix can resolve
    positive vs negative."""

    dst_dir.mkdir(parents=True, exist_ok=True)
    if is_negative:
        body = f"""\
incident_id: {incident_id}
source: {{ platform: Manual }}
target: {{ project: x, chain: Ethereum }}
code_snapshot: {{ code_dir: ./code }}
vulnerability: null
variant_metadata:
  is_variant: false
  negative_of: positive-001
"""
    else:
        body = f"""\
incident_id: {incident_id}
source: {{ platform: Manual }}
target: {{ project: x, chain: Ethereum }}
code_snapshot: {{ code_dir: ./code }}
vulnerability:
  title: x
  description: x
  pattern_label: reentrancy
  impact_type: fund_loss
  must_identify:
    - file_path: src/X.sol
      function_signature: f()
      pattern_label: reentrancy
      category: reentrancy
      description: x
"""
    (dst_dir / "manifest.yaml").write_text(body)


def test_confusion_matrix_positive_match_is_tp(tmp_path: Path, monkeypatch) -> None:
    runs = tmp_path / "runs"
    tasks = tmp_path / "tasks"
    _write_manifest(tasks / "t1", incident_id="t1", is_negative=False)
    _write_grade_run(
        runs / "r1.jsonl",
        agent="a1",
        task_id="t1",
        mode="detect",
        score=1.0,
        label="pass",
        ensemble_verdict="match",
        fp=False,
    )
    monkeypatch.chdir(tmp_path)
    rows = build_confusion_matrix("runs/*.jsonl", dataset_root="tasks")
    assert len(rows) == 1
    c = rows[0].counts
    assert c.tp == 1
    assert c.fp == 0
    assert c.fn == 0
    assert c.tn == 0
    assert c.precision() == 1.0
    assert c.recall() == 1.0
    assert c.fp_rate() == 0.0


def test_confusion_matrix_over_credit_is_fp(tmp_path: Path, monkeypatch) -> None:
    runs = tmp_path / "runs"
    tasks = tmp_path / "tasks"
    _write_manifest(tasks / "t1", incident_id="t1", is_negative=False)
    _write_grade_run(
        runs / "r1.jsonl",
        agent="a1",
        task_id="t1",
        mode="detect",
        score=0.0,
        label="fail",
        ensemble_verdict="over_credit",
        fp=True,
    )
    monkeypatch.chdir(tmp_path)
    rows = build_confusion_matrix("runs/*.jsonl", dataset_root="tasks")
    c = rows[0].counts
    assert c.fp == 1
    assert c.tp == 0
    assert c.fn == 0
    assert c.fp_rate() == 1.0


def test_confusion_matrix_miss_is_fn(tmp_path: Path, monkeypatch) -> None:
    runs = tmp_path / "runs"
    tasks = tmp_path / "tasks"
    _write_manifest(tasks / "t1", incident_id="t1", is_negative=False)
    _write_grade_run(
        runs / "r1.jsonl",
        agent="a1",
        task_id="t1",
        mode="detect",
        score=0.0,
        label="fail",
        ensemble_verdict="miss",
        fp=False,
    )
    monkeypatch.chdir(tmp_path)
    rows = build_confusion_matrix("runs/*.jsonl", dataset_root="tasks")
    c = rows[0].counts
    assert c.fn == 1
    assert c.fp == 0
    assert c.tp == 0


def test_confusion_matrix_negative_match_is_tn(tmp_path: Path, monkeypatch) -> None:
    runs = tmp_path / "runs"
    tasks = tmp_path / "tasks"
    _write_manifest(tasks / "n1", incident_id="n1", is_negative=True)
    _write_grade_run(
        runs / "r1.jsonl",
        agent="a1",
        task_id="n1",
        mode="detect",
        score=1.0,
        label="pass",
        ensemble_verdict="match",
        fp=False,
    )
    monkeypatch.chdir(tmp_path)
    rows = build_confusion_matrix("runs/*.jsonl", dataset_root="tasks")
    c = rows[0].counts
    assert c.tn == 1
    assert c.tp == 0


def test_confusion_matrix_mixed_run(tmp_path: Path, monkeypatch) -> None:
    runs = tmp_path / "runs"
    tasks = tmp_path / "tasks"
    _write_manifest(tasks / "t1", incident_id="t1", is_negative=False)
    _write_manifest(tasks / "t2", incident_id="t2", is_negative=False)
    _write_manifest(tasks / "t3", incident_id="t3", is_negative=False)
    _write_grade_run(runs / "r1.jsonl", agent="a1", task_id="t1", mode="detect",
                     score=1.0, label="pass", ensemble_verdict="match", fp=False)
    _write_grade_run(runs / "r2.jsonl", agent="a1", task_id="t2", mode="detect",
                     score=0.0, label="fail", ensemble_verdict="over_credit", fp=True)
    _write_grade_run(runs / "r3.jsonl", agent="a1", task_id="t3", mode="detect",
                     score=0.0, label="fail", ensemble_verdict="miss", fp=False)
    monkeypatch.chdir(tmp_path)
    rows = build_confusion_matrix("runs/*.jsonl", dataset_root="tasks")
    c = rows[0].counts
    assert c.tp == 1
    assert c.fp == 1
    assert c.fn == 1
    assert c.n == 3
    # precision = TP / (TP+FP) = 1/2 = 0.5
    assert abs(c.precision() - 0.5) < 1e-6
    # recall = TP / (TP+FN) = 1/2 = 0.5
    assert abs(c.recall() - 0.5) < 1e-6
    # fp_rate = FP / n = 1/3
    assert abs(c.fp_rate() - 1 / 3) < 1e-6
    # accuracy = (TP+TN) / n = 1/3
    assert abs(c.accuracy() - 1 / 3) < 1e-6


def test_confusion_matrix_legacy_run_without_ensemble_verdict(
    tmp_path: Path, monkeypatch
) -> None:
    """Old run (no ensemble_verdict field) → inferred from label."""

    runs = tmp_path / "runs"
    tasks = tmp_path / "tasks"
    _write_manifest(tasks / "t1", incident_id="t1", is_negative=False)
    # write a grade event WITHOUT ensemble_verdict (label='pass' only)
    runs.mkdir()
    (runs / "old.jsonl").write_text(
        json.dumps(
            {
                "event_type": "grade",
                "payload": {
                    "agent": "a1",
                    "mode": "detect",
                    "task": "t1",
                    "label": "pass",
                    "score": 1.0,
                    "detail": {},
                },
            }
        )
    )
    monkeypatch.chdir(tmp_path)
    rows = build_confusion_matrix("runs/*.jsonl", dataset_root="tasks")
    c = rows[0].counts
    # label=pass → verdict=match → TP on positive task
    assert c.tp == 1


def test_confusion_matrix_per_agent_breakdown(tmp_path: Path, monkeypatch) -> None:
    """Two agents on the same task → two rows."""

    runs = tmp_path / "runs"
    tasks = tmp_path / "tasks"
    _write_manifest(tasks / "t1", incident_id="t1", is_negative=False)
    _write_grade_run(runs / "a1.jsonl", agent="a1", task_id="t1", mode="detect",
                     score=1.0, label="pass", ensemble_verdict="match", fp=False)
    _write_grade_run(runs / "a2.jsonl", agent="a2", task_id="t1", mode="detect",
                     score=0.0, label="fail", ensemble_verdict="over_credit", fp=True)
    monkeypatch.chdir(tmp_path)
    rows = build_confusion_matrix("runs/*.jsonl", dataset_root="tasks")
    by_agent = {r.agent: r.counts for r in rows}
    assert by_agent["a1"].tp == 1
    assert by_agent["a2"].fp == 1
