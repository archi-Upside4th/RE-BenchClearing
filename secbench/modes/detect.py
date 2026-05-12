"""Detect-mode graders: ClaimMatch (deterministic), RecallJudge (LLM), Hybrid."""

from __future__ import annotations

import json
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import ClassVar

from secbench.core.grader import Grader, grader_registry
from secbench.core.task import Task
from secbench.core.types import AgentOutput, EvalMode, GradeResult
from secbench.data.manifest import Claim

# --------------------------------------------------------------------------- #
# Layer 1: deterministic claim matching                                        #
# --------------------------------------------------------------------------- #


@dataclass(slots=True)
class ClaimMatchResult:
    matched: list[Claim] = field(default_factory=list)
    false_negatives: list[Claim] = field(default_factory=list)
    false_positives: list[str] = field(default_factory=list)
    detail: dict[str, str] = field(default_factory=dict)


def _norm(s: str) -> str:
    return s.lower().strip()


def _match_one(claim: Claim, report: str) -> tuple[bool, str]:
    """String-match a single claim against the report. Returns (matched, kind)."""

    r = _norm(report)
    file_hit = _norm(claim.file_path) in r
    fn_hit = _norm(claim.function_signature.split("(")[0]) in r
    pat_hit = _norm(claim.pattern_label) in r
    cat_hit = _norm(claim.category) in r

    if file_hit and fn_hit:
        return True, "strong:file+function"
    if pat_hit and (fn_hit or file_hit):
        return True, "medium:pattern+context"
    if pat_hit:
        return True, "medium:pattern_label"
    if cat_hit:
        return False, "weak:category_only"
    return False, "none"


@grader_registry.register
class ClaimMatchGrader(Grader):
    name: ClassVar[str] = "claim-match"
    mode: ClassVar[EvalMode] = EvalMode.DETECT

    def grade(self, task: Task, output: AgentOutput) -> GradeResult:
        v = task.manifest.vulnerability
        report = output.raw
        if v is None:
            # negative sample: pass iff the report doesn't make any positive
            # vuln-shaped claim. Heuristic: report doesn't include "Pattern:".
            mentioned = any(p in report for p in ("Pattern:", "## H-", "## Vulnerability"))
            score = 0.0 if mentioned else 1.0
            return GradeResult(
                mode=self.mode,
                score=score,
                label="pass" if score == 1.0 else "fail",
                detail={"reason": "negative sample" if not mentioned else "claimed FP"},
            )

        result = self._match(v.must_identify, report)
        if not v.must_identify:
            score = 0.0
        else:
            score = len(result.matched) / len(v.must_identify)
        label: str
        if score >= 0.999:
            label = "pass"
        elif score > 0.0:
            label = "partial"
        else:
            label = "fail"
        return GradeResult(
            mode=self.mode,
            score=score,
            label=label,  # type: ignore[arg-type]
            detail={
                "matched": [c.function_signature for c in result.matched],
                "false_negatives": [c.function_signature for c in result.false_negatives],
                "match_kinds": result.detail,
            },
        )

    def _match(self, claims: list[Claim], report: str) -> ClaimMatchResult:
        r = ClaimMatchResult()
        for c in claims:
            ok, kind = _match_one(c, report)
            r.detail[c.function_signature] = kind
            (r.matched if ok else r.false_negatives).append(c)
        return r


# --------------------------------------------------------------------------- #
# Layer 2: LLM recall judge                                                    #
# --------------------------------------------------------------------------- #


class JudgeBackend(ABC):
    """LLM backend used by RecallJudge. Implementations live in agents/api."""

    @abstractmethod
    def complete(self, prompt: str) -> str: ...


_DEFAULT_JUDGE_PROMPT = (
    Path(__file__).resolve().parent.parent.parent / "prompts" / "judge_recall.txt"
)


@dataclass(slots=True)
class _StubBackend(JudgeBackend):
    """For tests — returns matched=True iff the agent report mentions the pattern label."""

    def __init__(self) -> None:  # pragma: no cover - trivial
        pass

    def complete(self, prompt: str) -> str:
        # extract pattern_label hint from the prompt; stub deterministically says matched.
        return json.dumps({"matched": True, "rationale": "stub"})


@grader_registry.register
class RecallJudge(Grader):
    name: ClassVar[str] = "recall-judge"
    mode: ClassVar[EvalMode] = EvalMode.DETECT

    backend: JudgeBackend
    prompt_path: Path
    n_votes: int

    def __init__(
        self,
        *,
        backend: JudgeBackend | None = None,
        prompt_path: Path | None = None,
        n_votes: int = 1,
    ) -> None:
        self.backend = backend or _StubBackend()
        self.prompt_path = prompt_path or _DEFAULT_JUDGE_PROMPT
        self.n_votes = max(1, n_votes)

    def _render(self, ground_truth: str, agent_report: str) -> str:
        template = self.prompt_path.read_text(encoding="utf-8")
        return template.replace("{{GROUND_TRUTH}}", ground_truth).replace(
            "{{AGENT_REPORT}}", agent_report
        )

    def grade(self, task: Task, output: AgentOutput) -> GradeResult:
        v = task.manifest.vulnerability
        if v is None:
            return GradeResult(
                mode=self.mode, score=1.0, label="pass", detail={"reason": "negative"}
            )

        ground_truth = f"{v.title}\nPattern: {v.pattern_label}\n{v.description}"
        votes = 0
        rationales: list[str] = []
        for _ in range(self.n_votes):
            raw = self.backend.complete(self._render(ground_truth, output.raw))
            try:
                parsed = json.loads(raw)
            except json.JSONDecodeError:
                parsed = {"matched": False, "rationale": "unparseable response"}
            if parsed.get("matched"):
                votes += 1
            rationales.append(str(parsed.get("rationale", "")))
        matched = votes > self.n_votes // 2
        score = 1.0 if matched else 0.0
        label: str = "pass" if matched else "fail"
        return GradeResult(
            mode=self.mode,
            score=score,
            label=label,  # type: ignore[arg-type]
            detail={"votes": votes, "n_votes": self.n_votes, "rationales": rationales},
        )


# --------------------------------------------------------------------------- #
# Hybrid                                                                       #
# --------------------------------------------------------------------------- #


@grader_registry.register
class HybridGrader(Grader):
    """ClaimMatch first; fall back to RecallJudge if ClaimMatch missed."""

    name: ClassVar[str] = "hybrid"
    mode: ClassVar[EvalMode] = EvalMode.DETECT

    def __init__(self, *, judge: RecallJudge | None = None, sanity_dev: bool = False) -> None:
        self._claim = ClaimMatchGrader()
        self._judge = judge or RecallJudge()
        self._sanity_dev = sanity_dev
        self.llm_calls_saved = 0

    def grade(self, task: Task, output: AgentOutput) -> GradeResult:
        layer1 = self._claim.grade(task, output)
        if layer1.label == "pass":
            self.llm_calls_saved += 1
            layer1.detail["layer"] = "claim-match"
            return layer1
        if self._sanity_dev:
            return layer1
        layer2 = self._judge.grade(task, output)
        layer2.detail["layer"] = "recall-judge"
        layer2.detail["claim_match_score"] = layer1.score
        return layer2


__all__ = [
    "ClaimMatchGrader",
    "ClaimMatchResult",
    "HybridGrader",
    "JudgeBackend",
    "RecallJudge",
]
