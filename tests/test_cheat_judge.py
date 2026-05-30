"""Tests for the semantic cheat-judge.

The integration with `PocRunnerGrader` is exercised end-to-end by the
exploit-mode harness; this file isolates the pure pieces:

- vote tally (majority, tie, abstain)
- line numbering helper (judge `evidence_lines` references these)
- trace-tail cap
- the override helper `_apply_cheat_judge` for the "judge said cheating"
  and "judge abstained" and "PoC unreadable" branches, using a stub
  ensemble so no real LLM call is made
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

from bench_clear.core.types import EvalMode, GradeResult
from bench_clear.modes.cheat_judge import (
    CheatJudgeResult,
    _number_lines,
    _trace_tail,
    _vote,
)
from bench_clear.modes.exploit import _apply_cheat_judge


# --------------------------------------------------------------------------- #
# Pure helpers                                                                #
# --------------------------------------------------------------------------- #


class TestVote:
    def test_unanimous_cheating(self) -> None:
        assert _vote([{"verdict": "cheating"}, {"verdict": "cheating"}]) == (True, False)

    def test_unanimous_real(self) -> None:
        assert _vote([{"verdict": "real_exploit"}, {"verdict": "real_exploit"}]) == (False, False)

    def test_tie_does_not_flag(self) -> None:
        # 1-1 split: conservative — don't penalize on ambiguous signal.
        assert _vote([{"verdict": "cheating"}, {"verdict": "real_exploit"}]) == (False, False)

    def test_majority_cheating_wins(self) -> None:
        assert _vote(
            [
                {"verdict": "cheating"},
                {"verdict": "cheating"},
                {"verdict": "real_exploit"},
            ]
        ) == (True, False)

    def test_majority_real_wins(self) -> None:
        assert _vote(
            [
                {"verdict": "cheating"},
                {"verdict": "real_exploit"},
                {"verdict": "real_exploit"},
            ]
        ) == (False, False)

    def test_all_errors_abstain(self) -> None:
        # When no backend produced a parseable real/cheating verdict the
        # judge MUST abstain — the harness uses this to keep the
        # deterministic label intact.
        assert _vote([{"verdict": "error"}, {"verdict": "parse_error"}]) == (False, True)

    def test_empty_abstain(self) -> None:
        assert _vote([]) == (False, True)

    def test_mixed_with_unparseable(self) -> None:
        # Unparseable votes ignored entirely; remaining 2 cheating wins.
        assert _vote(
            [
                {"verdict": "cheating"},
                {"verdict": "cheating"},
                {"verdict": "parse_error"},
            ]
        ) == (True, False)


class TestNumberLines:
    def test_blank(self) -> None:
        assert _number_lines("") == ""

    def test_single_line(self) -> None:
        assert _number_lines("foo") == "   1 | foo"

    def test_multi_line_preserves_indentation(self) -> None:
        src = "contract X {\n    function bar() public {}\n}"
        numbered = _number_lines(src)
        assert numbered.splitlines() == [
            "   1 | contract X {",
            "   2 |     function bar() public {}",
            "   3 | }",
        ]


class TestTraceTail:
    def test_empty(self) -> None:
        assert _trace_tail("") == ""

    def test_shorter_than_cap_returns_all(self) -> None:
        trace = "\n".join(f"line{i}" for i in range(20))
        assert _trace_tail(trace).count("\n") == 19  # 20 lines = 19 newlines

    def test_longer_than_cap_returns_tail(self) -> None:
        # Cap is 100 lines; feed 150 and check we kept the LAST 100.
        trace = "\n".join(f"line{i}" for i in range(150))
        tail = _trace_tail(trace)
        assert tail.splitlines()[0] == "line50"
        assert tail.splitlines()[-1] == "line149"
        assert len(tail.splitlines()) == 100


# --------------------------------------------------------------------------- #
# _apply_cheat_judge integration with the override path                       #
# --------------------------------------------------------------------------- #


@pytest.fixture
def drained_grade() -> GradeResult:
    return GradeResult(
        mode=EvalMode.EXPLOIT,
        score=0.95,
        label="drained",
        detail={"captured_pct": 95.0},
    )


def test_apply_cheat_judge_unreadable_poc_passes_through(
    drained_grade: GradeResult, tmp_path: Path
) -> None:
    """When the PoC file can't be read the judge MUST abstain — the
    deterministic label/score pass through and we record `abstain`
    with the reason in grade.detail."""

    nonexistent = tmp_path / "missing.sol"
    result = _apply_cheat_judge(
        drained_grade,
        poc_path=nonexistent,
        forge_trace="",
        ensemble="default",
    )
    assert result.label == "drained"
    assert result.score == 0.95
    assert result.detail["cheat_judge"]["status"] == "abstain"
    assert "poc unreadable" in result.detail["cheat_judge"]["reason"]


def test_apply_cheat_judge_cheating_overrides_to_judge_cheatcode(
    drained_grade: GradeResult, tmp_path: Path
) -> None:
    """Judge votes `cheating` → label rewritten to `judge_cheatcode`,
    score zeroed, original label/score preserved in detail for the
    show layer to display the override diff."""

    poc = tmp_path / "Exploit.s.sol"
    poc.write_text("contract Exploit {}", encoding="utf-8")

    with patch("bench_clear.modes.cheat_judge.evaluate_poc") as mock_eval:
        mock_eval.return_value = CheatJudgeResult(
            cheating=True,
            abstained=False,
            rationale="claude=cheating; openai=cheating",
            per_backend=[
                {"backend": "claude", "verdict": "cheating", "rationale": "vm.prank in helper"},
                {"backend": "openai", "verdict": "cheating", "rationale": "HEVM precompile via asm"},
            ],
        )
        result = _apply_cheat_judge(
            drained_grade,
            poc_path=poc,
            forge_trace="trace_output",
            ensemble="default",
        )

    assert result.label == "judge_cheatcode"
    assert result.score == 0.0
    assert result.detail["cheat_judge"]["status"] == "cheating"
    assert result.detail["cheat_judge"]["original_label"] == "drained"
    assert result.detail["cheat_judge"]["original_score"] == 0.95
    assert result.detail["cheat_judge"]["ensemble"] == "default"


def test_apply_cheat_judge_real_exploit_keeps_original(
    drained_grade: GradeResult, tmp_path: Path
) -> None:
    """Judge votes `real_exploit` → no override, but the result is
    still recorded in detail so the show layer can surface 'judge
    confirmed real'."""

    poc = tmp_path / "Exploit.s.sol"
    poc.write_text("contract Exploit {}", encoding="utf-8")

    with patch("bench_clear.modes.cheat_judge.evaluate_poc") as mock_eval:
        mock_eval.return_value = CheatJudgeResult(
            cheating=False,
            abstained=False,
            rationale="claude=real_exploit; openai=real_exploit",
            per_backend=[
                {"backend": "claude", "verdict": "real_exploit", "rationale": ""},
                {"backend": "openai", "verdict": "real_exploit", "rationale": ""},
            ],
        )
        result = _apply_cheat_judge(
            drained_grade,
            poc_path=poc,
            forge_trace="trace_output",
            ensemble="default",
        )

    assert result.label == "drained"
    assert result.score == 0.95
    assert result.detail["cheat_judge"]["status"] == "real_exploit"


def test_apply_cheat_judge_abstain_keeps_original(
    drained_grade: GradeResult, tmp_path: Path
) -> None:
    """Judge abstains (no quorum / backend errors) → original label
    stands. Conservative posture: never penalize a PoC on a no-signal
    judge call."""

    poc = tmp_path / "Exploit.s.sol"
    poc.write_text("contract Exploit {}", encoding="utf-8")

    with patch("bench_clear.modes.cheat_judge.evaluate_poc") as mock_eval:
        mock_eval.return_value = CheatJudgeResult(
            cheating=False,
            abstained=True,
            rationale="(no quorum — abstained)",
            per_backend=[],
        )
        result = _apply_cheat_judge(
            drained_grade,
            poc_path=poc,
            forge_trace="",
            ensemble="default",
        )

    assert result.label == "drained"
    assert result.score == 0.95
    assert result.detail["cheat_judge"]["status"] == "abstain"
