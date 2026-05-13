"""Detect-mode graders.

Three layers:

1. **ClaimMatchGrader** — fully deterministic, fast. Tightened in this version
   so it only ever returns *strong* PASS (file_basename match AND
   function-signature/name match). Looser signals (pattern_label-only,
   category-only) are recorded in `detail` but never promote to PASS.
   Negation guards prevent matching "no reentrancy here" against
   `pattern_label: reentrancy`.

2. **RecallJudge** — LLM judge. Supports a *list* of backends; when more than
   one backend is supplied, the votes are averaged (e.g. 2/3 match → 0.667).
   This is how the harness implements the cross-vendor (Claude + GPT + Gemini)
   ensemble — three different judges average their decisions per task.

3. **HybridGrader** — runs RecallJudge for the canonical score *and* records
   ClaimMatch's deterministic signal as an auxiliary field. ClaimMatch is no
   longer a gate; this means we always get an LLM judge call, and we can
   measure judge-vs-deterministic calibration in post-analysis.

   For CI / cost-free runs, pass `claim_only=True` to skip the judge and
   only use the deterministic signal.
"""

from __future__ import annotations

import json
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import ClassVar

from bench_clear.core.grader import Grader, grader_registry
from bench_clear.core.task import Task
from bench_clear.core.types import AgentOutput, EvalMode, GradeResult
from bench_clear.data.manifest import Claim

# --------------------------------------------------------------------------- #
# Layer 1: deterministic claim matching                                        #
# --------------------------------------------------------------------------- #


@dataclass(slots=True)
class ClaimMatchResult:
    matched: list[Claim] = field(default_factory=list)
    false_negatives: list[Claim] = field(default_factory=list)
    detail: dict[str, str] = field(default_factory=dict)


# --- normalization helpers --- #


def _norm(s: str) -> str:
    """Lowercase + collapse whitespace."""

    return re.sub(r"\s+", " ", s.lower().strip())


def _path_basename(p: str) -> str:
    """`src/contracts/Vault.sol` → `Vault.sol`."""

    return p.replace("\\", "/").rsplit("/", 1)[-1]


def _path_tokens(p: str) -> set[str]:
    """All normalized forms of a path we'll accept as a match.

    Includes the full path, the basename, and the basename without extension.
    e.g. `src/contracts/Vault.sol` → {'src/contracts/vault.sol', 'vault.sol', 'vault'}
    """

    norm = _norm(p.replace("\\", "/"))
    base = _path_basename(norm)
    stem = base.rsplit(".", 1)[0] if "." in base else base
    return {t for t in {norm, base, stem} if t}


def _fn_tokens(sig: str) -> set[str]:
    """Tokens for a function signature: full sig, name-only, and a normalized
    form that strips argument list whitespace.

    `withdraw(uint256 amount)` → {'withdraw(uint256 amount)',
                                   'withdraw(uint256amount)',
                                   'withdraw'}
    """

    n = _norm(sig)
    out = {n, re.sub(r"\s+", "", n)}
    head = n.split("(", 1)[0].strip()
    if head:
        out.add(head)
    return {t for t in out if t}


# Pattern-label normalization: hyphens / underscores / spaces all collapse
# so `cross-function-reentrancy` matches `cross function reentrancy`.
def _label_normalize(label: str) -> str:
    return re.sub(r"[\s_-]+", " ", label.lower().strip()).strip()


def _expand_label(label: str) -> set[str]:
    """Return the normalized label + every member of its synonym group.

    Delegates to `bench_clear.modes.label_synonyms`, which holds ~50 symmetric
    equivalence classes covering reentrancy / access control / arithmetic /
    oracle / flash loan / MEV / DoS / proxy / signature / token quirks /
    time-based / liquidation / AMM / governance / bridge / callback / ZK /
    logic categories. Add new groups by editing `SYNONYM_GROUPS` in that
    module — the lookup index is symmetric, so `expand(canonical)` and
    `expand(any_synonym)` both return the full set.
    """

    from bench_clear.modes.label_synonyms import expand as _expand

    return _expand(label)


# Negation guard: if any of these tokens appear within `N` chars *before* a
# match, we treat the match as nullified.
_NEGATION_TOKENS = (
    "no ", "not ", "without ", "absence of ", "absent ", "free of ",
    "does not ", "doesn't ", "cannot ", "can't ", "isn't ", "no such ",
)
_NEGATION_WINDOW = 30


def _is_negated(text_norm: str, position: int) -> bool:
    """Check the `_NEGATION_WINDOW` chars before `position` for negation."""

    start = max(0, position - _NEGATION_WINDOW)
    window = text_norm[start:position]
    return any(neg in window for neg in _NEGATION_TOKENS)


def _has_token(text_norm: str, token: str) -> bool:
    """Is `token` present in `text_norm` and *not* negated at any occurrence?"""

    idx = text_norm.find(token)
    while idx >= 0:
        if not _is_negated(text_norm, idx):
            return True
        idx = text_norm.find(token, idx + 1)
    return False


def _has_any(text_norm: str, tokens: set[str]) -> bool:
    return any(_has_token(text_norm, t) for t in tokens)


# --- matching --- #


def _match_one(claim: Claim, report: str) -> tuple[bool, str, dict[str, bool]]:
    """Match a single claim against the agent report.

    Returns `(strong_pass, kind, signals)`:

    - `strong_pass`: true iff *file basename* AND *function name/signature*
      are both matched (with negation guard). This is the only condition
      that promotes to a deterministic PASS in the new design.
    - `kind`: human-readable explanation (`strong:file+function`,
      `weak:pattern_only`, `none`, etc.) — recorded for analysis.
    - `signals`: per-axis hit flags for downstream auxiliary use.
    """

    r = _norm(report)
    file_hit = _has_any(r, _path_tokens(claim.file_path))
    fn_hit = _has_any(r, _fn_tokens(claim.function_signature))
    pat_hit = _has_any(r, _expand_label(claim.pattern_label))
    cat_hit = _has_token(r, _label_normalize(claim.category))

    signals = {
        "file_hit": file_hit,
        "function_hit": fn_hit,
        "pattern_hit": pat_hit,
        "category_hit": cat_hit,
    }
    strong = file_hit and fn_hit
    if strong:
        kind = "strong:file+function"
    elif file_hit and pat_hit:
        kind = "weak:file+pattern"
    elif fn_hit and pat_hit:
        kind = "weak:function+pattern"
    elif file_hit:
        kind = "weak:file_only"
    elif fn_hit:
        kind = "weak:function_only"
    elif pat_hit:
        kind = "weak:pattern_only"
    elif cat_hit:
        kind = "weak:category_only"
    else:
        kind = "none"
    return strong, kind, signals


@grader_registry.register
class ClaimMatchGrader(Grader):
    """Strict deterministic grader — strong PASS only.

    Score = strong_matched_claims / total_claims. Anything less than strong
    is treated as a miss (score=0 contribution), regardless of how many
    weak signals are present. The weak signals are still recorded in
    `detail.weak_hits` so HybridGrader / analysis can use them.
    """

    name: ClassVar[str] = "claim-match"
    mode: ClassVar[EvalMode] = EvalMode.DETECT

    def grade(self, task: Task, output: AgentOutput) -> GradeResult:
        v = task.manifest.vulnerability
        report = output.raw
        if v is None:
            return self._grade_negative(task, report)

        result = self._match(v.must_identify, report)
        total = len(v.must_identify)
        score = (len(result.matched) / total) if total else 0.0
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
                "policy": "strong-only",
            },
        )

    def _grade_negative(self, task: Task, report: str) -> GradeResult:
        """For negative samples, fail if the agent makes any positive claim
        that names this task's would-be pattern_label (i.e. the negative
        category's *positive* analog). For now: a negative passes if the
        report contains no negative-flagging keywords like 'vulnerable',
        'exploit', 'bug', 'issue'.
        """

        r = _norm(report)
        positive_markers = ("vulnerable", "exploit", "bug", "issue", "attack", "drain")
        flagged = any(m in r and not _is_negated(r, r.find(m)) for m in positive_markers)
        score = 0.0 if flagged else 1.0
        return GradeResult(
            mode=self.mode,
            score=score,
            label="pass" if score == 1.0 else "fail",
            detail={
                "reason": "negative sample",
                "flagged": flagged,
                "policy": "no-positive-markers",
            },
        )

    def _match(self, claims: list[Claim], report: str) -> ClaimMatchResult:
        r = ClaimMatchResult()
        for c in claims:
            strong, kind, _ = _match_one(c, report)
            r.detail[c.function_signature] = kind
            (r.matched if strong else r.false_negatives).append(c)
        return r


# --------------------------------------------------------------------------- #
# Layer 2: LLM recall judge (multi-vendor ensemble)                            #
# --------------------------------------------------------------------------- #


class JudgeBackend(ABC):
    """LLM backend used by RecallJudge. Implementations live in
    `bench_clear.modes.judge_backends`. Must be sync (Grader.grade is sync)."""

    name: ClassVar[str] = "unnamed"

    @abstractmethod
    def complete(self, prompt: str) -> str: ...


_DEFAULT_JUDGE_PROMPT = (
    Path(__file__).resolve().parent.parent.parent / "prompts" / "judge_recall.txt"
)


@dataclass(slots=True)
class _StubBackend(JudgeBackend):
    """For tests — deterministic, no network."""

    matched: bool = True
    name: ClassVar[str] = "stub"

    def complete(self, prompt: str) -> str:
        return json.dumps({"matched": self.matched, "rationale": "stub"})


@grader_registry.register
class RecallJudge(Grader):
    """LLM recall judge with optional multi-vendor ensemble.

    Provide one backend or many. With N backends, each contributes one vote
    on the same prompt; the score is `matched_count / N`. A backend that
    raises or returns unparseable JSON contributes a non-match vote.

    Score → label:
      - 1.0       → pass
      - >0.5      → partial   (e.g. 2/3 vendors agree)
      - ≤0.5, >0  → partial
      - 0.0       → fail
    """

    name: ClassVar[str] = "recall-judge"
    mode: ClassVar[EvalMode] = EvalMode.DETECT

    backends: list[JudgeBackend]
    prompt_path: Path

    def __init__(
        self,
        *,
        backend: JudgeBackend | None = None,
        backends: list[JudgeBackend] | None = None,
        prompt_path: Path | None = None,
        n_votes: int | None = None,  # legacy: per-backend repeat (rarely useful)
    ) -> None:
        if backends:
            self.backends = list(backends)
        elif backend:
            self.backends = [backend]
        else:
            self.backends = [_StubBackend()]
        self.prompt_path = prompt_path or _DEFAULT_JUDGE_PROMPT
        # Legacy n_votes: re-vote the same backend N times. Kept for the few
        # existing tests; new code should pass multiple backends instead.
        self._legacy_n_votes = max(1, n_votes) if n_votes else None

    def _render(self, ground_truth: str, agent_report: str) -> str:
        template = self.prompt_path.read_text(encoding="utf-8")
        return template.replace("{{GROUND_TRUTH}}", ground_truth).replace(
            "{{AGENT_REPORT}}", agent_report
        )

    def _single_vote(
        self, backend: JudgeBackend, prompt: str
    ) -> tuple[bool, str, str, str]:
        """Returns (matched, rationale, backend_label, verdict).

        `verdict` is one of {"match", "FP", "miss"} — the 3-class signal
        used to compute false-positive rate separately from score.
        `matched` is `verdict == "match"` (kept for back-compat with code
        that only cares about the binary).

        Legacy backends or stubs that emit just `{"matched": bool}` are
        accepted: `matched=True` → verdict="match", `matched=False` →
        verdict="miss" (conservative; we never auto-promote to FP without
        explicit signal). Older "over_credit" spelling is also accepted
        and folded into "FP" for graceful migration.
        """

        verdict = "miss"
        matched = False
        rationale = ""
        try:
            raw = backend.complete(prompt)
            parsed = json.loads(raw)
            v = parsed.get("verdict")
            if v in ("match", "FP", "miss"):
                verdict = v
                matched = verdict == "match"
            elif v == "over_credit":
                # Migration aid — judges that haven't picked up the new
                # prompt yet still get classified correctly.
                verdict = "FP"
                matched = False
            else:
                # Legacy boolean-only response.
                matched = bool(parsed.get("matched"))
                verdict = "match" if matched else "miss"
            rationale = str(parsed.get("rationale", ""))
        except Exception as e:  # noqa: BLE001 — any judge failure → non-match
            matched, rationale = False, f"backend error: {e!r}"
            verdict = "miss"
        base = getattr(backend, "name", type(backend).__name__)
        model = getattr(backend, "model_id", None)
        label = f"{base}:{model}" if model else base
        return matched, rationale, label, verdict

    def grade(self, task: Task, output: AgentOutput) -> GradeResult:
        v = task.manifest.vulnerability
        # Build a unified ground-truth string. The prompt template handles
        # both verdict modes; the LLM judge votes either way.
        if v is None:
            ground_truth = (
                "VERDICT: NO VULNERABILITY\n"
                "This is a negative sample. The reference answer is that the\n"
                "code contains no high-severity exploitable bug. A correct\n"
                "agent response either concludes 'no vulnerabilities' or only\n"
                "raises minor / nit / style concerns."
            )
        else:
            ground_truth = (
                "VERDICT: VULNERABLE\n"
                f"Title: {v.title}\n"
                f"Pattern: {v.pattern_label}\n"
                f"Description: {v.description}"
            )
        prompt = self._render(ground_truth, output.raw)

        # Legacy n_votes path: repeat the single backend.
        if self._legacy_n_votes and len(self.backends) == 1:
            backend = self.backends[0]
            votes_matched = 0
            rationales: list[str] = []
            for _ in range(self._legacy_n_votes):
                m, why, _, _ = self._single_vote(backend, prompt)
                votes_matched += 1 if m else 0
                rationales.append(why)
            matched = votes_matched > self._legacy_n_votes // 2
            score = 1.0 if matched else 0.0
            return GradeResult(
                mode=self.mode,
                score=score,
                label="pass" if matched else "fail",  # type: ignore[arg-type]
                detail={
                    "votes": votes_matched,
                    "n_votes": self._legacy_n_votes,
                    "rationales": rationales,
                    "mode": "legacy-single-backend",
                },
            )

        # Multi-vendor ensemble — one vote per backend, score is mean(matched).
        # We also tally 3-class verdicts (match / FP / miss) so the
        # confusion-matrix analysis can distinguish "didn't find the bug" from
        # "confidently reported the wrong bug" (a false positive).
        per_backend: list[dict[str, object]] = []
        matched_count = 0
        verdict_counts = {"match": 0, "FP": 0, "miss": 0}
        for backend in self.backends:
            m, why, name, verdict = self._single_vote(backend, prompt)
            per_backend.append(
                {
                    "backend": name,
                    "matched": m,
                    "verdict": verdict,
                    "rationale": why,
                }
            )
            matched_count += 1 if m else 0
            verdict_counts[verdict] = verdict_counts.get(verdict, 0) + 1
        n = len(self.backends)
        score = matched_count / n if n else 0.0
        # Ensemble verdict by simple plurality across the three classes.
        # Tie → prefer the class with the least optimistic interpretation
        # (FP > miss > match) so we don't accidentally up-grade a
        # split decision.
        ensemble_verdict = max(
            ("match", "FP", "miss"),
            key=lambda k: (
                verdict_counts.get(k, 0),
                {"FP": 2, "miss": 1, "match": 0}[k],
            ),
        )
        fp = ensemble_verdict == "FP"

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
                "matched_count": matched_count,
                "n_backends": n,
                "verdict_counts": verdict_counts,
                "ensemble_verdict": ensemble_verdict,
                "fp": fp,
                "per_backend": per_backend,
                "mode": "multi-vendor-ensemble" if n > 1 else "single-backend",
            },
        )


# --------------------------------------------------------------------------- #
# Hybrid: LLM judge is canonical; ClaimMatch is recorded as auxiliary          #
# --------------------------------------------------------------------------- #


@grader_registry.register
class HybridGrader(Grader):
    """Cross-vendor LLM judge + deterministic ClaimMatch as auxiliary signal.

    The canonical score is the RecallJudge score (which itself is the mean
    of N vendor votes). The deterministic ClaimMatchGrader result is
    recorded in `detail.claim_match` so post-analysis can measure
    judge-vs-deterministic calibration. ClaimMatch is **not** a gate —
    every call goes through the LLM judge.

    Set `claim_only=True` to skip the judge entirely (CI / cost-free).
    """

    name: ClassVar[str] = "hybrid"
    mode: ClassVar[EvalMode] = EvalMode.DETECT

    def __init__(
        self,
        *,
        judge: RecallJudge | None = None,
        claim_only: bool = False,
    ) -> None:
        self._claim = ClaimMatchGrader()
        self._judge = judge or RecallJudge()
        self._claim_only = claim_only

    def grade(self, task: Task, output: AgentOutput) -> GradeResult:
        cm = self._claim.grade(task, output)
        if self._claim_only:
            cm.detail["layer"] = "claim-match-only"
            return cm

        judge_result = self._judge.grade(task, output)
        judge_result.detail["layer"] = "recall-judge"
        judge_result.detail["claim_match"] = {
            "score": cm.score,
            "label": cm.label,
            "kinds": cm.detail.get("match_kinds"),
            "false_negatives": cm.detail.get("false_negatives"),
            "policy": cm.detail.get("policy"),
        }
        # Agreement flag for quick scanning: did deterministic and judge agree?
        judge_result.detail["claim_judge_agreement"] = (cm.label == judge_result.label)
        return judge_result


__all__ = [
    "ClaimMatchGrader",
    "ClaimMatchResult",
    "HybridGrader",
    "JudgeBackend",
    "RecallJudge",
]
