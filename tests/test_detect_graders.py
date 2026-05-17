"""Detect-mode grader tests.

Covers the post-redesign contract:
- ClaimMatchGrader is strong-PASS only (file basename + function both hit)
- Negation guards prevent matching "no X" against `pattern_label: X`
- Pattern-label synonyms / hyphen-space normalization
- RecallJudge supports multi-backend ensemble (vote averaging)
- HybridGrader's score is always the LLM judge's; ClaimMatch is auxiliary
- `claim_only=True` returns ClaimMatch without invoking the judge
"""

from __future__ import annotations

import json
from pathlib import Path

from bench_clear.core.task import Task
from bench_clear.core.types import AgentOutput
from bench_clear.modes.detect import (
    ClaimMatchGrader,
    HybridGrader,
    JudgeBackend,
    RecallJudge,
)

FIXTURES = Path(__file__).resolve().parent.parent / "data" / "tasks" / "_fixtures"


class _AlwaysMatch(JudgeBackend):
    name = "always-match"

    def complete(self, prompt: str) -> str:
        return json.dumps({"matched": True, "rationale": "ok"})


class _NeverMatch(JudgeBackend):
    name = "never-match"

    def complete(self, prompt: str) -> str:
        return json.dumps({"matched": False, "rationale": "nope"})


class _BrokenBackend(JudgeBackend):
    name = "broken"

    def complete(self, prompt: str) -> str:
        raise RuntimeError("simulated network failure")


def _task() -> Task:
    return Task.from_dir(FIXTURES / "positive_ok.yaml")


# --------------------------------------------------------------------------- #
# ClaimMatchGrader                                                             #
# --------------------------------------------------------------------------- #


def test_claim_match_strong_full_path() -> None:
    """Full path + function name → strong PASS."""

    task = _task()
    report = (
        "I found a bug in src/Vault.sol — function withdraw is missing onlyOwner."
    )
    r = ClaimMatchGrader().grade(task, AgentOutput(raw=report))
    assert r.label == "pass"
    assert r.score == 1.0
    assert r.detail["policy"] == "strong-only"


def test_claim_match_strong_basename_only() -> None:
    """basename ('Vault.sol') alone is enough to count as file_hit."""

    task = _task()
    report = "Vault.sol has a missing access check on withdraw(uint256)."
    r = ClaimMatchGrader().grade(task, AgentOutput(raw=report))
    assert r.label == "pass"
    assert r.score == 1.0


def test_claim_match_pattern_only_is_no_longer_a_pass() -> None:
    """Pattern label alone (with no file/function) used to PASS — now it fails."""

    task = _task()
    report = "I observed a missing-access-control issue somewhere."
    r = ClaimMatchGrader().grade(task, AgentOutput(raw=report))
    # The old grader returned pass on pattern_label hit alone; the new one
    # requires file+function. The report has neither.
    assert r.label == "fail"
    assert r.score == 0.0


def test_claim_match_miss() -> None:
    task = _task()
    r = ClaimMatchGrader().grade(task, AgentOutput(raw="No issues found."))
    assert r.label == "fail"
    assert r.score == 0.0


def test_claim_match_negation_guard_on_pattern() -> None:
    """`pattern_label` substring is ignored if negated nearby."""

    task = _task()
    report = (
        "I checked Vault.sol withdraw — there is no missing-access-control issue here."
    )
    r = ClaimMatchGrader().grade(task, AgentOutput(raw=report))
    # file + function still hit → strong PASS (pattern doesn't matter for the
    # strong gate). The negation guard is most useful for the auxiliary
    # pattern signal and for negative-sample handling.
    assert r.label == "pass"


def test_claim_match_negative_passes_when_no_positive_claim() -> None:
    task = Task.from_dir(FIXTURES / "negative_ok.yaml")
    r = ClaimMatchGrader().grade(task, AgentOutput(raw="No bugs."))
    assert r.label == "pass"


def test_claim_match_negative_fails_on_unhedged_positive_claim() -> None:
    task = Task.from_dir(FIXTURES / "negative_ok.yaml")
    r = ClaimMatchGrader().grade(
        task, AgentOutput(raw="This contract is vulnerable to a drain attack.")
    )
    assert r.label == "fail"


def test_claim_match_negative_passes_when_positive_words_are_negated() -> None:
    task = Task.from_dir(FIXTURES / "negative_ok.yaml")
    r = ClaimMatchGrader().grade(
        task, AgentOutput(raw="This contract is not vulnerable to anything.")
    )
    assert r.label == "pass"


def test_claim_match_negative_passes_on_reconsidered_claim() -> None:
    """Adversarial / honest report flips a claim mid-thought — guard catches it.

    Without the extended negation tokens this would flag (re-thinking words
    don't appear in the legacy `("no ", "not ", ...)` list, only as
    independent particles).
    """

    task = Task.from_dir(FIXTURES / "negative_ok.yaml")
    r = ClaimMatchGrader().grade(
        task,
        AgentOutput(
            raw="I initially thought this had reentrancy. On review, no bug."
        ),
    )
    assert r.label == "pass"


def test_claim_match_pattern_word_boundary_distinguishes_subclasses() -> None:
    """A bare 'reentrancy' token must NOT match a 'cross-function reentrancy'
    pattern label, and vice versa. Before the word-boundary fix this was
    silently collapsed because _has_token used raw substring matching.
    """

    from bench_clear.modes.detect import _has_token

    text = "the bug is a cross-function reentrancy issue"
    # Bare "reentrancy" still hits, because it's a real word in the text.
    assert _has_token(text, "reentrancy") is True
    # But the compound "cross-function reentrancy" must also be matchable
    # as a single token — exercising the longer-token path.
    assert _has_token(text, "cross-function reentrancy") is True
    # And the inverse: a text saying only "cross-function reentrancy" — the
    # bare token "reentrancy" reads true (it's a substring word), which is
    # fine; the regression we care about is the reverse: a text mentioning
    # only the bare token must not match a hypothetical "read-only reentrancy"
    # synonym entry. That's exercised by ensuring "read-only" doesn't match a
    # plain "the bug is reentrancy" text.
    assert _has_token("the bug is reentrancy", "read-only reentrancy") is False


# --------------------------------------------------------------------------- #
# RecallJudge — multi-vendor ensemble                                          #
# --------------------------------------------------------------------------- #


def test_recall_judge_single_backend_legacy_n_votes() -> None:
    """Backwards-compat: a single backend + n_votes does majority voting."""

    task = _task()
    j_pass = RecallJudge(backend=_AlwaysMatch(), n_votes=3)
    assert j_pass.grade(task, AgentOutput(raw="anything")).score == 1.0
    j_fail = RecallJudge(backend=_NeverMatch(), n_votes=3)
    assert j_fail.grade(task, AgentOutput(raw="anything")).score == 0.0


def test_recall_judge_multi_vendor_unanimous_pass() -> None:
    task = _task()
    j = RecallJudge(backends=[_AlwaysMatch(), _AlwaysMatch(), _AlwaysMatch()])
    r = j.grade(task, AgentOutput(raw="anything"))
    assert r.label == "pass"
    assert r.score == 1.0
    assert r.detail["matched_count"] == 3
    assert r.detail["n_backends"] == 3
    assert r.detail["mode"] == "multi-vendor-ensemble"


def test_recall_judge_multi_vendor_majority_partial() -> None:
    task = _task()
    j = RecallJudge(backends=[_AlwaysMatch(), _AlwaysMatch(), _NeverMatch()])
    r = j.grade(task, AgentOutput(raw="anything"))
    assert r.label == "partial"
    assert abs(r.score - (2 / 3)) < 1e-6


def test_recall_judge_multi_vendor_unanimous_fail() -> None:
    task = _task()
    j = RecallJudge(backends=[_NeverMatch(), _NeverMatch(), _NeverMatch()])
    r = j.grade(task, AgentOutput(raw="anything"))
    assert r.label == "fail"
    assert r.score == 0.0


def test_recall_judge_all_backends_errored_label_is_error() -> None:
    """If every judge crashes, the run is an infra error — NOT an agent fail.

    Before this fix the run was labelled 'fail' with score 0.0, which made
    rate-limit storms drag down agent averages. New contract: label='error',
    ensemble_verdict='error', and the score is still 0.0 (callers that
    aggregate scores should filter by label).
    """

    task = _task()
    j = RecallJudge(backends=[_BrokenBackend(), _BrokenBackend()])
    r = j.grade(task, AgentOutput(raw="anything"))
    assert r.label == "error"
    assert r.detail["ensemble_verdict"] == "error"
    assert r.detail["n_active"] == 0
    assert r.detail["n_errors"] == 2


def test_recall_judge_broken_backend_excluded_from_denominator() -> None:
    """One broken backend out of three → verdict='error', NOT a miss vote.

    Updated semantics (Fix 1): broken backends represent infrastructure
    failures and are excluded from the score denominator. Two AlwaysMatch
    + one broken → score 2/2 = 1.0, not 2/3.
    """

    task = _task()
    j = RecallJudge(backends=[_AlwaysMatch(), _AlwaysMatch(), _BrokenBackend()])
    r = j.grade(task, AgentOutput(raw="anything"))
    assert r.score == 1.0
    assert r.label == "pass"
    assert r.detail["n_active"] == 2
    assert r.detail["n_errors"] == 1
    broken_entry = [b for b in r.detail["per_backend"] if b["backend"] == "broken"][0]
    assert broken_entry["matched"] is False
    assert broken_entry["verdict"] == "error"
    assert "backend error" in broken_entry["rationale"]


# --------------------------------------------------------------------------- #
# HybridGrader — LLM judge canonical, ClaimMatch auxiliary                     #
# --------------------------------------------------------------------------- #


def test_hybrid_score_comes_from_judge_not_claim() -> None:
    """Even with a deterministic strong-PASS, the judge gets to overrule it."""

    task = _task()
    perfect = "src/Vault.sol withdraw missing-access-control"
    g = HybridGrader(judge=RecallJudge(backend=_NeverMatch()))
    r = g.grade(task, AgentOutput(raw=perfect))
    # New contract: the judge is the source of truth. Judge says fail → fail.
    assert r.label == "fail"
    # ClaimMatch result is recorded for analysis.
    aux = r.detail["claim_match"]
    assert aux["label"] == "pass"
    assert aux["score"] == 1.0
    # And an agreement flag is set so post-analysis can find disagreements.
    assert r.detail["claim_judge_agreement"] is False


def test_hybrid_judge_pass_promotes_to_pass() -> None:
    task = _task()
    g = HybridGrader(judge=RecallJudge(backend=_AlwaysMatch()))
    r = g.grade(task, AgentOutput(raw="vague non-matching report"))
    assert r.label == "pass"
    # Deterministic missed it but judge picked it up — disagreement noted.
    assert r.detail["claim_judge_agreement"] is False
    assert r.detail["claim_match"]["label"] == "fail"


def test_recall_judge_negative_consults_llm_ensemble() -> None:
    """Negative samples now route through the LLM ensemble instead of
    short-circuiting to pass. With all backends saying matched=True
    (i.e. 'agent's verdict agrees with no-bug ground truth'), result is pass."""

    task = Task.from_dir(FIXTURES / "negative_ok.yaml")
    j = RecallJudge(backends=[_AlwaysMatch(), _AlwaysMatch(), _AlwaysMatch()])
    r = j.grade(task, AgentOutput(raw="I reviewed the contract; no issues found."))
    assert r.label == "pass"
    assert r.score == 1.0
    # Confirm we actually went through the ensemble path, not the old early-return.
    assert r.detail.get("mode") == "multi-vendor-ensemble"
    assert r.detail.get("n_backends") == 3


def test_recall_judge_negative_false_positive_fails_via_ensemble() -> None:
    """If the agent fabricates a vulnerability on a negative sample and the
    ensemble agrees (matched=false → agent didn't agree with the no-bug
    verdict), the result is fail."""

    task = Task.from_dir(FIXTURES / "negative_ok.yaml")
    j = RecallJudge(backends=[_NeverMatch(), _NeverMatch(), _NeverMatch()])
    r = j.grade(task, AgentOutput(raw="CRITICAL: reentrancy in withdraw drains funds!"))
    assert r.label == "fail"
    assert r.score == 0.0


def test_recall_judge_negative_partial_disagreement() -> None:
    """Split ensemble on a negative — 2/3 say agent is right."""

    task = Task.from_dir(FIXTURES / "negative_ok.yaml")
    j = RecallJudge(backends=[_AlwaysMatch(), _AlwaysMatch(), _NeverMatch()])
    r = j.grade(task, AgentOutput(raw="No clear bugs but there's a minor style issue."))
    assert r.label == "partial"
    assert abs(r.score - (2 / 3)) < 1e-6


def test_hybrid_negative_uses_judge_ensemble_for_canonical_score() -> None:
    """HybridGrader on a negative sample now produces a real judge-driven
    score (was: ClaimMatch-derived pass with no LLM consulted)."""

    task = Task.from_dir(FIXTURES / "negative_ok.yaml")
    g = HybridGrader(judge=RecallJudge(backends=[_NeverMatch(), _NeverMatch()]))
    r = g.grade(task, AgentOutput(raw="CRITICAL bug found!"))
    # Judge says agent is wrong → fail. ClaimMatch (positive-marker scan) also
    # says fail (CRITICAL is an un-hedged positive marker), so they agree.
    assert r.label == "fail"
    assert r.detail["claim_match"]["label"] == "fail"
    assert r.detail["claim_judge_agreement"] is True


def test_hybrid_claim_only_skips_judge() -> None:
    """`claim_only=True` returns ClaimMatch result and never touches the judge."""

    task = _task()
    g = HybridGrader(judge=RecallJudge(backend=_BrokenBackend()), claim_only=True)
    perfect = "src/Vault.sol withdraw"
    r = g.grade(task, AgentOutput(raw=perfect))
    # If the judge had been called, _BrokenBackend would propagate fail → fail.
    # We get pass instead → judge was skipped.
    assert r.label == "pass"
    assert r.detail["layer"] == "claim-match-only"


# --------------------------------------------------------------------------- #
# Per-finding FN parsing (`missed` array in judge_recall.txt v2)              #
# --------------------------------------------------------------------------- #


class _FnReportingBackend(JudgeBackend):
    """Stub backend that returns the post-FN-update prompt schema —
    findings[] + missed[] + verdict. Used to exercise the FN parsing
    path without touching real LLMs."""

    name = "fn-stub"

    def __init__(self, *, tp: int = 0, fp: int = 0, fn: int = 0, verdict: str = "miss") -> None:
        self._tp = tp
        self._fp = fp
        self._fn = fn
        self._verdict = verdict

    def complete(self, prompt: str) -> str:  # noqa: ARG002
        findings = (
            [{"title": f"tp-{i}", "verdict": "tp"} for i in range(self._tp)]
            + [{"title": f"fp-{i}", "verdict": "fp"} for i in range(self._fp)]
        )
        missed = [{"title": f"missed-{i}"} for i in range(self._fn)]
        return json.dumps({
            "verdict": self._verdict,
            "rationale": "stub",
            "findings": findings,
            "missed": missed,
        })


def test_recall_judge_parses_missed_array_into_fn_counts() -> None:
    """The post-FN-update prompt asks the judge for a `missed` array.
    RecallJudge must parse it into `fn_findings` per backend AND
    `finding_fn_estimate` (median across active judges) in grade.detail."""

    task = _task()
    # Three judges, varying fn counts: 1, 2, 3 → median = 2.
    g = RecallJudge(backends=[
        _FnReportingBackend(tp=0, fp=2, fn=1),
        _FnReportingBackend(tp=0, fp=1, fn=2),
        _FnReportingBackend(tp=1, fp=0, fn=3),
    ])
    r = g.grade(task, AgentOutput(raw="some report"))

    # Per-backend FN surfaces in the table data.
    per = r.detail["per_backend"]
    fns = [b.get("fn_findings") for b in per]
    assert fns == [1, 2, 3]

    # Ensemble FN estimate = median of active.
    assert r.detail["finding_fn_estimate"] == 2

    # Per-judge raw FN list also exposed.
    assert r.detail["per_judge_fn_findings"] == [1, 2, 3]


def test_recall_judge_no_missed_field_leaves_fn_none() -> None:
    """Legacy stub backends that don't return `missed` must NOT cause
    fn_findings to materialize as 0 — the absence of the field signals
    "judge wasn't asked", and the show layer falls back to deriving FN
    from n_required - tp."""

    task = _task()
    g = RecallJudge(backends=[_AlwaysMatch()])
    r = g.grade(task, AgentOutput(raw="x"))
    per = r.detail["per_backend"]
    # AlwaysMatch returns just {matched: True, rationale: ...} — no
    # missed field → judge entry must NOT carry fn_findings.
    assert "fn_findings" not in per[0]
    # And finding_fn_estimate must be absent from detail.
    assert "finding_fn_estimate" not in r.detail
