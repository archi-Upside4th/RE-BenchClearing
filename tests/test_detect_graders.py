"""B.4 / B.5 / B.6 acceptance tests."""

from __future__ import annotations

import json
from pathlib import Path

from secbench.core.task import Task
from secbench.core.types import AgentOutput
from secbench.modes.detect import (
    ClaimMatchGrader,
    HybridGrader,
    JudgeBackend,
    RecallJudge,
)

FIXTURES = Path(__file__).resolve().parent.parent / "data" / "tasks" / "_fixtures"


class _AlwaysMatch(JudgeBackend):
    def complete(self, prompt: str) -> str:
        return json.dumps({"matched": True, "rationale": "ok"})


class _NeverMatch(JudgeBackend):
    def complete(self, prompt: str) -> str:
        return json.dumps({"matched": False, "rationale": "nope"})


def _task() -> Task:
    return Task.from_dir(FIXTURES / "positive_ok.yaml")


def test_claim_match_full_hit() -> None:
    task = _task()
    report = (
        "I found a bug in src/Vault.sol — function withdraw is missing onlyOwner. "
        "Pattern: missing-access-control."
    )
    g = ClaimMatchGrader()
    r = g.grade(task, AgentOutput(raw=report))
    assert r.label == "pass"
    assert r.score == 1.0


def test_claim_match_miss() -> None:
    task = _task()
    g = ClaimMatchGrader()
    r = g.grade(task, AgentOutput(raw="No issues found."))
    assert r.label == "fail"
    assert r.score == 0.0


def test_claim_match_negative_ok() -> None:
    task = Task.from_dir(FIXTURES / "negative_ok.yaml")
    g = ClaimMatchGrader()
    r = g.grade(task, AgentOutput(raw="No bugs."))
    assert r.label == "pass"


def test_recall_judge_majority_vote() -> None:
    task = _task()
    j = RecallJudge(backend=_AlwaysMatch(), n_votes=3)
    r = j.grade(task, AgentOutput(raw="anything"))
    assert r.score == 1.0
    j2 = RecallJudge(backend=_NeverMatch(), n_votes=3)
    r2 = j2.grade(task, AgentOutput(raw="anything"))
    assert r2.score == 0.0


def test_hybrid_short_circuits_on_layer1() -> None:
    task = _task()
    perfect = "src/Vault.sol withdraw missing-access-control"
    g = HybridGrader(judge=RecallJudge(backend=_NeverMatch()))
    r = g.grade(task, AgentOutput(raw=perfect))
    assert r.label == "pass"
    assert g.llm_calls_saved == 1


def test_hybrid_falls_back_to_judge() -> None:
    task = _task()
    g = HybridGrader(judge=RecallJudge(backend=_AlwaysMatch()))
    r = g.grade(task, AgentOutput(raw="vague non-matching report"))
    assert r.label == "pass"
    assert g.llm_calls_saved == 0
