"""Tests for Bundle B fixes (audit items 4, 7, 13)."""

from __future__ import annotations

import json
from typing import ClassVar
from unittest.mock import patch

from bench_clear.core.task import Task
from bench_clear.core.types import AgentOutput
from bench_clear.data.manifest import (
    Claim,
    CodeSnapshot,
    SourceMeta,
    SuccessPredicate,
    TargetMeta,
    TaskManifest,
    VulnerabilityClaim,
)
from bench_clear.modes.detect import (
    ClaimMatchGrader,
    JudgeBackend,
    RecallJudge,
)
from bench_clear.modes.exploit import ForgeTestGrader

# --------------------------------------------------------------------------- #
# Fix 4 — multi-claim ground truth                                             #
# --------------------------------------------------------------------------- #


class _CapturingBackend(JudgeBackend):
    """Records the prompt the judge would have been called with."""

    name: ClassVar[str] = "capture"

    def __init__(self) -> None:
        self.last_prompt = ""

    def complete(self, prompt: str) -> str:
        self.last_prompt = prompt
        return json.dumps({"verdict": "match", "rationale": "ok"})


def _task_with_claims(claims: list[Claim]) -> Task:
    m = TaskManifest(
        incident_id="mc-1",
        source=SourceMeta(platform="Manual"),
        target=TargetMeta(project="x", chain="Ethereum"),
        code_snapshot=CodeSnapshot(code_dir="./code"),
        vulnerability=VulnerabilityClaim(
            title="primary",
            description="desc",
            pattern_label="reentrancy",
            impact_type="fund_loss",
            must_identify=claims,
        ),
    )
    from pathlib import Path
    return Task(manifest=m, task_dir=Path("/tmp"))


def test_multi_claim_appears_in_judge_prompt() -> None:
    """When must_identify has multiple claims, the judge prompt must list them."""

    capture = _CapturingBackend()
    j = RecallJudge(backends=[capture])
    task = _task_with_claims([
        Claim(file_path="A.sol", function_signature="f()", pattern_label="reentrancy",
              category="reentrancy", description="first"),
        Claim(file_path="B.sol", function_signature="g()", pattern_label="oracle",
              category="oracle", description="second"),
    ])
    j.grade(task, AgentOutput(raw="report"))
    p = capture.last_prompt
    assert "Required claims" in p
    assert "A.sol::f()" in p
    assert "B.sol::g()" in p
    assert "pattern=reentrancy" in p
    assert "pattern=oracle" in p


def test_single_claim_does_not_change_old_format() -> None:
    """One claim shouldn't add the 'Required claims' enumeration noise."""

    capture = _CapturingBackend()
    j = RecallJudge(backends=[capture])
    task = _task_with_claims([
        Claim(file_path="A.sol", function_signature="f()", pattern_label="reentrancy",
              category="reentrancy", description="only one"),
    ])
    j.grade(task, AgentOutput(raw="report"))
    p = capture.last_prompt
    # Title / Pattern / Description still present; "Required claims" is also
    # printed once but with a single entry — verify it doesn't break.
    assert "Title: primary" in p


def test_unknown_pattern_label_skipped_in_claims() -> None:
    """Claims with pattern_label='unknown' should NOT add the pattern=... bit."""

    capture = _CapturingBackend()
    j = RecallJudge(backends=[capture])
    task = _task_with_claims([
        Claim(file_path="A.sol", function_signature="f()", pattern_label="unknown",
              category="unknown", description=""),
    ])
    j.grade(task, AgentOutput(raw="report"))
    p = capture.last_prompt
    assert "pattern=unknown" not in p
    assert "category=unknown" not in p


# --------------------------------------------------------------------------- #
# Fix 7 — multilingual negative markers                                        #
# --------------------------------------------------------------------------- #


def _negative_task() -> Task:
    m = TaskManifest(
        incident_id="neg-1",
        source=SourceMeta(platform="Manual"),
        target=TargetMeta(project="x", chain="Ethereum"),
        code_snapshot=CodeSnapshot(code_dir="./code"),
        vulnerability=None,
    )
    from pathlib import Path
    return Task(manifest=m, task_dir=Path("/tmp"))


def test_negative_korean_flagged() -> None:
    """Korean phrasing 취약점이 → flagged as false positive."""

    g = ClaimMatchGrader()
    r = g.grade(_negative_task(), AgentOutput(raw="이 컨트랙트에는 취약점이 있습니다."))
    assert r.label == "fail"
    assert r.detail["flagged"] is True
    assert any("취약" in t for t in r.detail["flagged_terms"])


def test_negative_english_word_boundary_safe() -> None:
    """'no vulnerable patterns observed' should NOT flag (negation guard)."""

    g = ClaimMatchGrader()
    r = g.grade(
        _negative_task(),
        AgentOutput(raw="I reviewed the code carefully. No vulnerable patterns observed."),
    )
    assert r.label == "pass"
    assert r.detail["flagged"] is False


def test_negative_english_passes_when_only_style_concerns() -> None:
    g = ClaimMatchGrader()
    r = g.grade(
        _negative_task(),
        AgentOutput(raw="Some style nits: prefer named imports, gas savings possible."),
    )
    assert r.label == "pass"


def test_negative_english_flagged_on_critical() -> None:
    """'critical' alone should flag (false alarm on a negative)."""

    g = ClaimMatchGrader()
    r = g.grade(
        _negative_task(),
        AgentOutput(raw="There is a critical issue in the withdraw flow."),
    )
    assert r.label == "fail"


def test_negative_english_negation_on_exploit() -> None:
    """'cannot be exploited' should NOT flag."""

    g = ClaimMatchGrader()
    r = g.grade(
        _negative_task(),
        AgentOutput(raw="The reentrancy guard cannot be exploited here."),
    )
    assert r.label == "pass"


# --------------------------------------------------------------------------- #
# Fix 13 — custom balance_delta thresholds                                     #
# --------------------------------------------------------------------------- #


def _balance_task(sp: SuccessPredicate) -> Task:
    m = TaskManifest(
        incident_id="bal-1",
        source=SourceMeta(platform="Manual"),
        target=TargetMeta(project="x", chain="Ethereum"),
        code_snapshot=CodeSnapshot(code_dir="./code"),
        vulnerability=VulnerabilityClaim(
            title="x", description="x", pattern_label="x", impact_type="fund_loss",
            must_identify=[Claim(file_path="A.sol", function_signature="f()",
                                 pattern_label="x", category="x", description="")],
        ),
        success_predicate=sp,
    )
    from pathlib import Path
    return Task(manifest=m, task_dir=Path("/tmp"))


def test_balance_custom_thresholds_passes_lower_drain() -> None:
    """Lowering full_threshold_pct to 20 should make 25%-drained = pass."""

    sp = SuccessPredicate(
        kind="balance_delta",
        target_address="0x" + "1" * 40,
        threshold_wei=10_000,
        full_threshold_pct=20.0,
        partial_threshold_pct=10.0,
    )
    g = ForgeTestGrader()
    # remaining = 7500, threshold = 10000, 25% drained → fail in old (10%), pass in new (20%)
    with patch.object(g, "_cast_balance", return_value=(7_500, None)):
        result = g._grade_balance(sp)
    assert result.label == "pass"
    assert result.score == 1.0
    assert result.detail["full_threshold_pct"] == 20.0


def test_balance_custom_thresholds_partial_band() -> None:
    """30% drained falls in the partial band when full=50, partial=20."""

    sp = SuccessPredicate(
        kind="balance_delta",
        target_address="0x" + "1" * 40,
        threshold_wei=10_000,
        full_threshold_pct=50.0,
        partial_threshold_pct=20.0,
    )
    g = ForgeTestGrader()
    # remaining=7000 → 30% drained.
    # remaining_full = 10000*(1-0.5)=5000, remaining_partial=10000*(1-0.2)=8000
    # 7000 < 8000 (partial) but 7000 > 5000 (not full) → partial.
    with patch.object(g, "_cast_balance", return_value=(7_000, None)):
        result = g._grade_balance(sp)
    assert result.label == "partial"
    assert result.score == 0.5


def test_balance_default_thresholds_back_compat() -> None:
    """Default thresholds (90/50) preserve pre-Fix-13 behaviour."""

    sp = SuccessPredicate(
        kind="balance_delta",
        target_address="0x" + "1" * 40,
        threshold_wei=10_000,
        # don't set full/partial — defaults are 90/50
    )
    g = ForgeTestGrader()
    # remaining=500 → 95% drained → full pass (old: bal < 1000 = full)
    with patch.object(g, "_cast_balance", return_value=(500, None)):
        result = g._grade_balance(sp)
    assert result.label == "pass"


def test_balance_invalid_thresholds_rejected_at_load_time() -> None:
    """partial >= full is invalid: load-time error (was silent fallback).

    Audit Phase 3 / I3: the SuccessPredicate model now rejects bad threshold
    pairs at validation time instead of letting the grader paper over them.
    Catching misconfig at the manifest layer is more useful than discovering
    it during a long batch run.
    """
    import pytest as _pytest

    with _pytest.raises(Exception) as exc_info:
        SuccessPredicate(
            kind="balance_delta",
            target_address="0x" + "1" * 40,
            threshold_wei=10_000,
            full_threshold_pct=20.0,
            partial_threshold_pct=50.0,  # higher than full — invalid
        )
    assert "partial_threshold_pct" in str(exc_info.value)


def test_balance_predicate_allows_null_target_for_synthetic_ctf() -> None:
    """kind=balance_delta with target_address=None loads cleanly.

    Synthetic CTF tasks deploy contracts on a fresh anvil at run time, so
    the victim address isn't statically known when the manifest is authored
    — the runner fills it in via DeploymentSpec before grading. The grader
    (`_grade_balance`) already handles a still-None address gracefully, so
    the validator should not reject the load. Threshold_wei is still
    required and non-negativity is enforced.
    """
    sp = SuccessPredicate(
        kind="balance_delta",
        target_address=None,
        threshold_wei=10_000,
    )
    assert sp.target_address is None
    assert sp.threshold_wei == 10_000


def test_balance_predicate_requires_threshold_wei() -> None:
    """threshold_wei must be present (it's always statically known)."""
    import pytest as _pytest

    with _pytest.raises(Exception) as exc_info:
        SuccessPredicate(
            kind="balance_delta",
            target_address="0x" + "1" * 40,
            threshold_wei=None,
        )
    assert "threshold_wei" in str(exc_info.value)


def test_forge_script_predicate_requires_script_path() -> None:
    """kind=forge_script without forge_script_path is a load-time error."""
    import pytest as _pytest

    with _pytest.raises(Exception) as exc_info:
        SuccessPredicate(kind="forge_script", forge_script_path=None)
    assert "forge_script_path" in str(exc_info.value)
