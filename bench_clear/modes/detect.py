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
from typing import Any, ClassVar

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
# match, we treat the match as nullified. The list intentionally covers
# common hedging phrases ("ruled out", "false positive") and re-thinking
# moves ("on review", "after closer inspection") that flip a positive
# claim, so adversarial reports that flip mid-sentence don't slip through.
_NEGATION_TOKENS = (
    "no ",
    "not ",
    "without ",
    "absence of ",
    "absent ",
    "free of ",
    "does not ",
    "doesn't ",
    "cannot ",
    "can't ",
    "isn't ",
    "no such ",
    "never ",
    "neither ",
    "none of ",
    "ruled out ",
    "false positive ",
    "false-positive ",
    "on review ",
    "on closer ",
    "after review ",
    "after closer ",
)
_NEGATION_WINDOW = 30


def _is_negated(text_norm: str, position: int) -> bool:
    """Check the `_NEGATION_WINDOW` chars before `position` for negation."""

    start = max(0, position - _NEGATION_WINDOW)
    window = text_norm[start:position]
    return any(neg in window for neg in _NEGATION_TOKENS)


def _has_token(text_norm: str, token: str) -> bool:
    """Is `token` present in `text_norm` and *not* negated at any occurrence?

    Uses word-boundary matching so the short token ``"reentrancy"`` does NOT
    fire on the longer compound ``"cross-function reentrancy"`` — the two
    refer to distinct taxonomy classes and the synonym groups separate
    them deliberately. We escape the token because pattern labels can
    contain regex metacharacters (e.g. ``"erc-721"``, ``"call.value()"``).
    """

    # ``\b`` only treats ASCII word characters as word boundaries, which is
    # what we want here — pattern labels are lowercase ASCII after _norm().
    # For CJK / numeric tokens (Korean class names, "0day", etc.) we fall
    # back to a plain substring check at the same negation gate.
    if not token:
        return False
    if any(ch.isalpha() and ord(ch) < 128 for ch in token):
        regex = re.compile(r"\b" + re.escape(token) + r"\b")
        for m in regex.finditer(text_norm):
            if not _is_negated(text_norm, m.start()):
                return True
        return False
    # No ASCII letters → no word-boundary semantics; use raw find.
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
        """Pass iff the report contains no unhedged "vulnerability claim" marker.

        Fix 7: marker matching is now word-boundary aware (re-search, not
        plain substring) and covers both English and Korean phrasings to
        avoid false positives on reports that include words like "exploits"
        or "vulnerable to compilation errors". Every match site is checked
        through `_is_negated` so phrases like "no exploit possible" don't
        flag the report.
        """

        r = _norm(report)
        # The patterns are deliberately specific — they should fire on
        # phrasings like "I found a critical bug" but not on incidental
        # mentions like "no vulnerable patterns observed" or "bug-bounty
        # disclosure". Korean equivalents pair "취약" / "버그" / "익스플로잇"
        # with a confident verb particle.
        positive_patterns = (
            r"\bvulnerab(?:le|ility|ilities)\b",
            r"\bexploit(?:able|s|ed)?\b",
            r"\bbug\b",
            r"\battack(?:er|s)?\b",
            r"\bdrain(?:s|ed|ing)?\b",
            r"\b(?:critical|high[- ]severity)\b",
            # Korean — confident vulnerability claims
            r"취약(?:점|성)",
            r"버그가? 있",
            r"익스플로잇",
            r"공격(?:이|가|을)? 가능",
            r"드레인",
        )
        flagged_terms: list[str] = []
        for pat in positive_patterns:
            for m in re.finditer(pat, r):
                if not _is_negated(r, m.start()):
                    flagged_terms.append(m.group(0))
                    break  # one site is enough per pattern
        flagged = bool(flagged_terms)
        score = 0.0 if flagged else 1.0
        return GradeResult(
            mode=self.mode,
            score=score,
            label="pass" if score == 1.0 else "fail",
            detail={
                "reason": "negative sample",
                "flagged": flagged,
                "flagged_terms": flagged_terms,
                "policy": "no-positive-markers-multilingual",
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


_DEFAULT_JUDGE_PROMPT = Path(__file__).resolve().parent.parent.parent / "prompts" / "judge_prompt"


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
        # Optional live-dashboard handle (set externally by cli.py before
        # calling grade()). When non-None, the grader fires
        # `dashboard.update_judge(model, status)` around each backend
        # vote so the judges panel animates pending→running→done/error
        # in real time. None preserves the historical no-op behavior.
        self.dashboard: Any = None

    def _render(self, ground_truth: str, agent_report: str) -> str:
        template = self.prompt_path.read_text(encoding="utf-8")
        return template.replace("{{GROUND_TRUTH}}", ground_truth).replace(
            "{{AGENT_REPORT}}", agent_report
        )

    def _single_vote(
        self, backend: JudgeBackend, prompt: str, *, agent_report: str = ""
    ) -> tuple[bool, str, str, str, dict[str, object]]:
        """Returns (matched, rationale, backend_label, verdict, extras).

        `extras` carries optional per-judge metadata that not all backends
        provide (e.g. per-finding TP/FP counts from the extended prompt).
        Keys, when present:
          - "tp_findings" (int): number of report findings the judge
            classified as matching ground-truth bugs.
          - "fp_findings" (int): number of report findings the judge
            classified as spurious / hallucinated.
          - "finding_titles" (list[str]): short titles for human review.

        `verdict` is one of {"match", "FP", "miss", "error"} — the 4-class
        signal used to compute false-positive rate separately from score.
        `matched` is `verdict == "match"` (kept for back-compat with code
        that only cares about the binary).

        `"error"` is reserved for backend infrastructure failures (network
        error, rate-limit, unparseable response). Errors are excluded from
        the score denominator so infrastructure noise doesn't dilute agent
        quality scores.

        Legacy backends or stubs that emit just `{"matched": bool}` are
        accepted: `matched=True` → verdict="match", `matched=False` →
        verdict="miss" (conservative; we never auto-promote to FP without
        explicit signal). Older "over_credit" spelling is also accepted
        and folded into "FP" for graceful migration.
        """

        verdict = "miss"
        matched = False
        rationale = ""
        cache_hit = False
        # Per-finding counts the judge enumerated. None when the judge
        # didn't return a `findings` array (legacy / stub backends), so
        # downstream code can distinguish "no FPs" from "wasn't asked".
        findings_tp: int | None = None
        findings_fp: int | None = None
        findings_fn: int | None = None
        findings_titles: list[str] = []
        missed_titles: list[str] = []
        # Per-claim majority inputs.
        # Preferred: `claims_covered` = explicit covered=true claim indices
        # from the judge's `claims` array (`claims_explicit` True). A claim
        # the judge doesn't mark covered is treated as NOT covered — closes
        # the "forgot to list a miss → silent over-credit" gap.
        # Legacy fallback: `missed_indices` from the old `missed` array
        # (`missed_indexed_ok` True); covered is inferred as the complement.
        claims_covered: list[int] = []
        claims_explicit: bool = False
        missed_indices: list[int] = []
        missed_indexed_ok: bool = False
        # Per-claim evidence quotes (L2 grounding): claim_index → the verbatim
        # span the judge copied from the agent report to justify covered=true.
        # Used after parsing to verify the quote actually occurs in the report.
        claims_quotes: dict[int, str] = {}
        # Raw judge `findings[]` entries — needed by the severity-score
        # grader downstream of this call. Filled inside the try-block when
        # the judge returns the new prompt's per-finding fields.
        findings_for_severity: list[dict[str, object]] = []
        try:
            from bench_clear.modes import judge_cache

            model_for_cache = str(
                getattr(backend, "model_id", None)
                or getattr(backend, "name", type(backend).__name__)
            )
            cached = judge_cache.get(prompt, model_for_cache)
            if cached is not None:
                raw = cached.response
                cache_hit = True
            else:
                raw = backend.complete(prompt)
                judge_cache.put(prompt, model_for_cache, raw)
            parsed = json.loads(raw)
            # The judge no longer votes a match/FP/miss verdict — the grader
            # DERIVES the classification from `claims` (coverage) + `findings`
            # (tp/fp). We still accept a legacy `verdict`/`matched` field from
            # old prompts / cached responses and fold it into a synthesized
            # coverage signal in grade(). `verdict` here is an INTERNAL status:
            #   "legacy_match" / "legacy_miss"  → legacy coverage hint
            #   "ok"                            → structured response, derive
            #   "error"                         → infra failure (parse/HTTP)
            v = parsed.get("verdict")
            if v in ("match", "miss", "FP") or v == "over_credit":
                # Legacy LLM verdict. match → full coverage hint; anything
                # else (miss/FP/over_credit) → no coverage hint.
                matched = v == "match"
                verdict = "legacy_match" if matched else "legacy_miss"
            elif "matched" in parsed:
                # Legacy boolean-only response.
                matched = bool(parsed["matched"])
                verdict = "legacy_match" if matched else "legacy_miss"
            else:
                # Structured (claims/findings) response — no legacy verdict.
                # Resolved to "ok" or "error" after parsing below.
                verdict = "ok"
                matched = False
            rationale = str(parsed.get("rationale", ""))

            def _coerce_idx(v: object) -> int | None:
                if isinstance(v, bool):  # bool is an int subclass — reject
                    return None
                if isinstance(v, int):
                    return v
                if isinstance(v, str) and v.strip().isdigit():
                    return int(v.strip())
                return None

            # Per-finding enumeration (new in the extended prompt). Skip
            # silently if the judge returned no `findings` field — the
            # caller will treat the absence as "this judge didn't report".
            findings_raw = parsed.get("findings")
            # Severity-score plumbing: pass the raw findings list through
            # so the outer grade() can compute the severity calibration
            # score using the manifest's truth severities. Backward
            # compatible — empty list when judge omits the new fields.
            # (Already initialized above the try; just reset here.)
            findings_for_severity = []
            if isinstance(findings_raw, list):
                findings_tp = 0
                findings_fp = 0
                for f in findings_raw:
                    if not isinstance(f, dict):
                        continue
                    fv = str(f.get("verdict", "")).lower()
                    title = str(f.get("title", "")).strip()
                    if title:
                        findings_titles.append(title[:80])
                    if fv == "tp":
                        findings_tp += 1
                    elif fv == "fp":
                        findings_fp += 1
                    # Collect the fields the severity scorer needs. Don't
                    # validate here — the scorer normalizes + reports skips.
                    findings_for_severity.append(
                        {
                            "title": title,
                            "verdict": fv,
                            "ai_severity": f.get("ai_severity"),
                            "matched_claim_label": f.get("matched_claim_label"),
                            "matched_decoy_label": f.get("matched_decoy_label"),
                            # Normalized vulnerability category this finding
                            # asserts (new in the extended prompt). For an `fp`
                            # this is the category the agent falsely flagged, so
                            # downstream analysis can break FPs down by category.
                            # None when the judge omitted it (legacy prompt).
                            "category": (str(f.get("category") or "").strip() or None),
                            # 1-based required-claim index this tp finding maps to
                            # (None for fp / legacy). Used for TP dedup + the
                            # findings↔claims cross-check below.
                            "claim_index": _coerce_idx(f.get("claim_index")),
                        }
                    )

            # Preferred: explicit per-claim `claims` array. One entry per
            # required claim with covered=true/false. `claims_explicit` is
            # True iff every entry has a valid index — then the judge's
            # covered-set is exactly the covered=true entries and any claim
            # NOT listed is treated as not covered (conservative).
            claims_raw = parsed.get("claims")
            if isinstance(claims_raw, list) and claims_raw:
                claims_covered = []
                claims_explicit = True
                fn_count = 0
                for c in claims_raw:
                    if not isinstance(c, dict):
                        continue
                    idx = _coerce_idx(c.get("claim_index"))
                    if idx is None:
                        claims_explicit = False
                        continue
                    covered = bool(c.get("covered"))
                    if covered:
                        claims_covered.append(idx)
                        q = str(c.get("evidence_quote") or "").strip()
                        if q:
                            claims_quotes[idx] = q
                    else:
                        fn_count += 1
                        title = str(c.get("title", "")).strip()
                        if title:
                            missed_titles.append(title[:80])
                findings_fn = fn_count
            else:
                # Legacy fallback: the old `missed`-only schema.
                missed_raw = parsed.get("missed")
                if isinstance(missed_raw, list):
                    findings_fn = 0
                    missed_indices = []
                    missed_indexed_ok = True
                    for m in missed_raw:
                        if not isinstance(m, dict):
                            continue
                        findings_fn += 1
                        title = str(m.get("title", "")).strip()
                        if title:
                            missed_titles.append(title[:80])
                        idx = _coerce_idx(m.get("claim_index"))
                        if idx is None:
                            missed_indexed_ok = False
                        else:
                            missed_indices.append(idx)

            # --- L2 deterministic reconciliation -------------------------
            # Don't take the judge's word for coverage/counts; reconcile them
            # against the evidence quote and the findings↔claims linkage.
            def _norm(s: object) -> str:
                return re.sub(r"\s+", " ", str(s or "")).strip().lower()

            report_norm = _norm(agent_report)

            # (a) Evidence grounding. A covered claim must quote a verbatim
            # span that actually occurs in the agent report. We only enforce
            # this on quote-aware judges (those that supplied ≥1 quote for a
            # covered claim) so legacy/no-quote backends aren't punished for a
            # field they never emit. An unverifiable covered claim is demoted
            # to a miss — this kills fabricated / hallucinated coverage and
            # vague "gestured-at" credit.
            if claims_explicit and report_norm and claims_quotes:
                report_tokens = set(re.findall(r"[a-z0-9_]+", report_norm))

                def _grounded(q: str) -> bool:
                    # A covered claim's quote is grounded if it occurs VERBATIM
                    # in the report, OR — to allow a faithful PARAPHRASE (weaker
                    # judges summarize the mechanism instead of copy-pasting) —
                    # if a strong majority of its significant tokens (function
                    # names / identifiers) appear in the report. A fabricated
                    # quote that invents terms absent from the report fails both
                    # and is demoted. This is anti-hallucination grounding that
                    # does NOT punish paraphrase (an exact-substring-only check
                    # rewarded copy-paste and demoted correct paraphrased
                    # coverage, flipping true positives to misses).
                    if len(q) >= 12 and q in report_norm:
                        return True
                    toks = [t for t in re.findall(r"[a-z0-9_]+", q) if len(t) >= 4]
                    if len(toks) < 3:
                        return False  # too little signal to corroborate
                    hits = sum(1 for t in toks if t in report_tokens)
                    return hits / len(toks) >= 0.6

                verified = [i for i in claims_covered if _grounded(_norm(claims_quotes.get(i, "")))]
                demoted = [i for i in claims_covered if i not in verified]
                if demoted:
                    claims_covered = verified
                    findings_fn = (findings_fn or 0) + len(demoted)

            # (b) TP dedup + findings↔claims cross-check. Recompute the TP
            # count deterministically rather than trusting the judge's tally:
            #   - tp findings carrying a claim_index count ONCE per distinct
            #     index (kills duplicate-restatement inflation), and only when
            #     that index is actually in the verified covered set (a tp
            #     finding for an uncovered claim is an internal contradiction);
            #   - tp findings without an index fall back to dedup by title.
            # Only runs when the judge returned a findings array with indices;
            # otherwise the original count stands (back-compat).
            if findings_for_severity:
                covered_set = set(claims_covered)
                tp_indices: set[int] = set()
                tp_untitled: set[str] = set()
                fp_keys: set[tuple[str, str]] = set()
                indexed_any = False
                for f in findings_for_severity:
                    fv = str(f.get("verdict", "")).lower()
                    ci = f.get("claim_index")
                    if fv == "tp":
                        if isinstance(ci, int):
                            indexed_any = True
                            # cross-check: credit only verified-covered claims
                            if not claims_explicit or ci in covered_set:
                                tp_indices.add(ci)
                        else:
                            tp_untitled.add(_norm(f.get("title")))
                    elif fv == "fp":
                        fp_keys.add((_norm(f.get("category")), _norm(f.get("title"))))
                tp_untitled.discard("")
                if indexed_any:
                    findings_tp = len(tp_indices) + len(tp_untitled)
                if fp_keys or findings_fp == 0:
                    findings_fp = len(fp_keys)

            # Resolve a structured "ok" response with NO usable signal at all
            # (no claims, no findings, no legacy missed array) to an error —
            # we can neither score coverage nor classify it, so it must not
            # count as a real vote.
            if verdict == "ok" and not (
                claims_explicit or findings_for_severity or missed_indexed_ok
            ):
                verdict = "error"

            # Detect rate-limit / network / missing-key responses that
            # backends signal in the rationale rather than via an exception.
            if (
                verdict in ("legacy_miss", "legacy_match", "ok")
                and rationale
                and any(
                    tok in rationale.lower()
                    for tok in (
                        # Any HTTP 4xx/5xx the backends surface as
                        # `http <code>: ...` is infrastructure, not a real
                        # "miss" vote — exclude it from the score denominator.
                        # Previously only 429/5xx were caught, so a 400/401/403
                        # (e.g. "API key not valid") leaked through as a counted
                        # miss and poisoned the ensemble.
                        "http 4",
                        "http 5",
                        "rate-limit",
                        "rate_limit",
                        "api key not valid",
                        "invalid api key",
                        "invalid_argument",
                        "no anthropic_api_key",
                        "no openai_api_key",
                        "no gemini_api_key",
                        "no openrouter_api_key",
                        "network:",
                        "empty response",
                    )
                )
            ):
                verdict = "error"
                matched = False
        except Exception as e:  # noqa: BLE001 — any judge failure → error
            matched, rationale = False, f"backend error: {e!r}"
            verdict = "error"
        base = getattr(backend, "name", type(backend).__name__)
        model = getattr(backend, "model_id", None)
        label = f"{base}:{model}" if model else base
        if cache_hit:
            # Mark visibly in the rationale so `bench-clear show` reflects
            # which votes came from cache vs a fresh API call.
            rationale = f"[cache hit] {rationale}"
        extras: dict[str, object] = {}
        if findings_tp is not None:
            extras["tp_findings"] = findings_tp
        if findings_fp is not None:
            extras["fp_findings"] = findings_fp
        if findings_fn is not None:
            extras["fn_findings"] = findings_fn
        if findings_titles:
            extras["finding_titles"] = findings_titles
        if missed_titles:
            extras["missed_titles"] = missed_titles
        # Per-claim majority inputs. Prefer the explicit `claims` boolean
        # list; fall back to the legacy indexed `missed` set. grade() uses
        # whichever is present to run the per-claim vote.
        if claims_explicit:
            extras["claims_covered"] = claims_covered
            extras["claims_explicit"] = True
        elif missed_indexed_ok:
            extras["missed_indices"] = missed_indices
            extras["missed_indexed_ok"] = True
        # Per-judge audit metadata (C10 served_model, C11 reasoning_tokens).
        # Backends in `bench_clear.modes.judge_backends` set `last_meta` after
        # parsing the response body; legacy / test backends (e.g. _StubBackend)
        # may not, so guard with getattr. Cache hits short-circuit the network
        # call entirely so there's no fresh meta — skip them rather than
        # surfacing stale data from a previous call.
        last_meta = getattr(backend, "last_meta", None)
        if isinstance(last_meta, dict) and last_meta and not cache_hit:
            served = last_meta.get("served_model")
            if served is not None:
                extras["served_model"] = served
            if "reasoning_tokens" in last_meta:
                extras["reasoning_tokens"] = last_meta["reasoning_tokens"]
            if "output_tokens" in last_meta:
                extras["output_tokens"] = last_meta["output_tokens"]
        # Raw per-finding records (with ai_severity / matched_claim_label /
        # matched_decoy_label) for the severity-score grader. Always
        # forwarded — the scorer no-ops when fields are missing.
        if findings_for_severity:
            extras["severity_findings"] = findings_for_severity
        return matched, rationale, label, verdict, extras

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
            # Build the ground-truth block. Skip the Pattern line when it's
            # the "unknown"/empty placeholder. Enumerate every must_identify
            # claim so the judge sees all of them, not just the top-level one.
            lines = [
                "VERDICT: VULNERABLE",
                f"Title: {v.title}",
            ]
            pat = (v.pattern_label or "").strip()
            if pat and pat.lower() != "unknown":
                lines.append(f"Pattern: {pat}")
            lines.append(f"Description: {v.description}")

            if v.must_identify:
                lines.append("")
                lines.append("Required claims (the agent must identify ALL of these):")
                for i, c in enumerate(v.must_identify, start=1):
                    fp_part = c.file_path or "(unspecified file)"
                    fn_part = c.function_signature or "(unspecified function)"
                    cat = (c.category or "").strip()
                    pl = (c.pattern_label or "").strip()
                    extra = []
                    if pl and pl.lower() != "unknown":
                        extra.append(f"pattern={pl}")
                    if cat and cat.lower() != "unknown":
                        extra.append(f"category={cat}")
                    # Severity (optional on legacy manifests; required for
                    # the severity-score grader to apply the 4x4 matrix).
                    if c.severity:
                        extra.append(f"severity={c.severity}")
                    suffix = f" ({', '.join(extra)})" if extra else ""
                    lines.append(f"  {i}. {fp_part}::{fn_part}{suffix}")
                    if c.description:
                        lines.append(f"     — {c.description}")
            ground_truth = "\n".join(lines)
        prompt = self._render(ground_truth, output.raw)

        # Legacy n_votes path: repeat the single backend.
        if self._legacy_n_votes and len(self.backends) == 1:
            backend = self.backends[0]
            votes_matched = 0
            rationales: list[str] = []
            for _ in range(self._legacy_n_votes):
                m, why, _, _, _ = self._single_vote(backend, prompt, agent_report=output.raw)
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

        # Multi-vendor ensemble. Key invariants:
        # - error votes (rate-limit / network / unparseable) stay out of the
        #   score denominator, so free-tier flakes don't dilute scores.
        # - label derives from the score, not the raw match ratio.
        # - FP wins only on a strict majority (>n_active/2); otherwise the
        #   split is "ambiguous", not a false alarm.
        per_backend: list[dict[str, object]] = []
        # verdict_counts / matched_count are DERIVED post-loop from each
        # judge's structured coverage + findings (the judge no longer votes a
        # match/FP/miss). Only the error tally is counted live, since errors
        # are excluded from the denominator.
        verdict_counts = {"match": 0, "FP": 0, "miss": 0, "error": 0}
        n_error_judges = 0
        # Per active judge: {entry, covered:set[int], jfp:int} — the record the
        # post-loop derivation uses to classify each judge and the ensemble.
        judge_recs: list[dict[str, object]] = []
        # Negative-sample per-judge "clean" votes (True iff the judge saw no
        # false-positive findings — i.e. it agrees the agent correctly reported
        # nothing). Only populated when n_claims == 0.
        neg_clean_votes: list[bool] = []
        # Per-judge per-finding counts. We collect the active (non-error)
        # judges' tp/fp counts separately so the ensemble-level estimate
        # uses the median (more stable than mean against a single chatty
        # outlier judge that enumerates many spurious findings).
        per_judge_tp: list[int] = []
        per_judge_fp: list[int] = []
        per_judge_fn: list[int] = []
        # Per-judge FALSE-POSITIVE finding records (verdict == "fp"), each
        # carrying its asserted `category`. One inner list per active judge
        # that returned a findings array; used after the loop to surface a
        # category breakdown of the agent's false positives.
        per_judge_fp_findings: list[list[dict[str, object]]] = []
        # Per-backend score for the canonical ensemble score. When a judge
        # returned a `missed` array (the post-FN-update prompt), this is
        # that judge's PER-CLAIM RECALL: (n_claims - n_missed) / n_claims.
        # That makes scoring bundling-agnostic — an agent that correctly
        # describes 2 of 3 required claims inside one finding block scores
        # 2/3 regardless of how it grouped them, and a mischaracterized
        # claim the judge put in `missed` is simply not credited. When the
        # judge returned no `missed` (legacy / stub backends), we fall back
        # to the binary match vote (1.0 / 0.0) so the ensemble mean reduces
        # to the historical `matched_count / n_active`.
        n_claims = len(v.must_identify) if (v and v.must_identify) else 0
        # Per-claim majority inputs: each active judge that returned a
        # fully-indexed `missed` array contributes its set of missed claim
        # indices. After the loop, for each required claim we count how
        # many of these "provider" judges left it covered and credit the
        # claim iff a strict majority did. This is robust to a single
        # lenient/harsh judge in a way the per-backend recall mean is not.
        provider_missed_sets: list[set[int]] = []
        # Per-backend severity score results. Only computed when the
        # manifest carries severity on must_identify entries; otherwise
        # left empty and the ensemble detail omits the severity block.
        from bench_clear.modes import severity_score as _sev

        truth_sev_map: dict[str, str] = _sev.build_truth_severity_map(v.must_identify) if v else {}
        per_backend_severity: list[_sev.SeverityScoreResult] = []
        # Live-dashboard pre-seed: mark every backend as pending so the
        # judges panel renders all rows up front rather than popping in
        # one at a time. Stays a no-op when no dashboard is wired.
        if self.dashboard is not None:
            for b in self.backends:
                model_id = getattr(b, "model_id", None) or getattr(b, "name", type(b).__name__)
                self.dashboard.update_judge(str(model_id), "pending")
        for backend in self.backends:
            model_id = getattr(backend, "model_id", None) or getattr(
                backend, "name", type(backend).__name__
            )
            if self.dashboard is not None:
                self.dashboard.update_judge(str(model_id), "running")
            m, why, name, verdict, extras = self._single_vote(
                backend, prompt, agent_report=output.raw
            )
            if self.dashboard is not None:
                self.dashboard.update_judge(
                    str(model_id), "error" if verdict == "error" else "done"
                )
            entry: dict[str, object] = {
                "backend": name,
                "matched": m,
                "verdict": verdict,
                "rationale": why,
            }
            # Carry per-finding counts onto the per-backend entry so they
            # show up in `bench-clear show` and downstream analysis.
            if "tp_findings" in extras:
                entry["tp_findings"] = extras["tp_findings"]
            if "fp_findings" in extras:
                entry["fp_findings"] = extras["fp_findings"]
            if "fn_findings" in extras:
                entry["fn_findings"] = extras["fn_findings"]
            if "finding_titles" in extras:
                entry["finding_titles"] = extras["finding_titles"]
            if "missed_titles" in extras:
                entry["missed_titles"] = extras["missed_titles"]
            # Raw per-finding records (verdict + category + ai_severity +
            # matched labels). Carried onto the per-backend entry so the
            # JSONL preserves WHICH category each finding — especially each
            # false positive — was, not just the tp/fp counts.
            if "severity_findings" in extras:
                entry["findings"] = extras["severity_findings"]
            # Per-judge audit fields. Carry the requested model id alongside
            # served / token counts so the audit at show-time can compare
            # them without parsing the `backend` label string. Only included
            # when the backend captured a response body (not on cache hits
            # or auth/network short-circuits).
            req_model = getattr(backend, "model_id", None)
            if req_model is not None:
                entry["model"] = req_model
            for k in ("served_model", "reasoning_tokens", "output_tokens"):
                if k in extras:
                    entry[k] = extras[k]
            # Severity calibration score for this backend. Skip judges that
            # errored out — we don't want their (empty) findings dragging
            # the ensemble average toward zero.
            if truth_sev_map and verdict != "error":
                sev_findings = extras.get("severity_findings") or []
                if isinstance(sev_findings, list):
                    sev_result = _sev.score_findings(sev_findings, truth_sev_map)
                    per_backend_severity.append(sev_result)
                    entry["severity_score"] = sev_result.to_dict()
            per_backend.append(entry)
            if verdict == "error":
                n_error_judges += 1
                continue

            # --- active judge: collect structured signals ---
            tpf = extras.get("tp_findings")
            fpf = extras.get("fp_findings")
            fnf = extras.get("fn_findings")
            if isinstance(tpf, int):
                # Safety net: a TP count can never exceed the number of
                # required claims (the per-finding dedup in _single_vote
                # already enforces this when claim_index is present).
                per_judge_tp.append(min(tpf, n_claims) if n_claims > 0 else tpf)
            if isinstance(fpf, int):
                per_judge_fp.append(fpf)
            if isinstance(fnf, int):
                per_judge_fn.append(fnf)
            # Stash this judge's FP finding records (with category) for the
            # post-loop category breakdown.
            sevf = extras.get("severity_findings")
            if isinstance(sevf, list):
                per_judge_fp_findings.append(
                    [
                        f
                        for f in sevf
                        if isinstance(f, dict) and str(f.get("verdict", "")).lower() == "fp"
                    ]
                )

            def _clean(idxs: object) -> set[int]:
                lst = idxs if isinstance(idxs, list) else []
                return {
                    int(i)
                    for i in lst
                    if isinstance(i, int) and not isinstance(i, bool) and 1 <= int(i) <= n_claims
                }

            # This judge's covered-claim set. Preferred: explicit
            # `claims_covered` (post-L2-verification). Fallback: legacy indexed
            # `missed`. Last resort: a legacy match/miss hint → full / no
            # coverage. EVERY active judge becomes a per-claim provider, so the
            # majority vote always sees the full panel (no separate match-vote
            # path).
            if extras.get("claims_explicit") and n_claims > 0:
                covered = _clean(extras.get("claims_covered"))
            elif extras.get("missed_indexed_ok") and n_claims > 0:
                covered = set(range(1, n_claims + 1)) - _clean(extras.get("missed_indices"))
            elif n_claims > 0:
                covered = set(range(1, n_claims + 1)) if verdict == "legacy_match" else set()
            else:
                covered = set()  # negative sample — no required claims
            if n_claims > 0:
                provider_missed_sets.append(set(range(1, n_claims + 1)) - covered)

            jfp = fpf if isinstance(fpf, int) else 0
            # Negative samples: this judge clears the agent iff it saw no FP
            # findings (legacy match hint counts as clean; legacy miss doesn't).
            if n_claims == 0:
                neg_clean_votes.append(
                    jfp == 0 if isinstance(fpf, int) else verdict == "legacy_match"
                )
            judge_recs.append({"entry": entry, "covered": covered, "jfp": jfp})
        n_backends = len(self.backends)
        n_active = n_backends - n_error_judges
        verdict_counts["error"] = n_error_judges

        # Ensemble TP/FP/FN = MEAN of the per-judge counts (averaged over the
        # active judges that returned a findings array). Fractional by design —
        # e.g. judges reporting 3 and 0 FPs average to 1.5 — so every judge is
        # weighted equally. None when no judge returned a findings array. (Note:
        # the 0–1 score is unaffected; it comes from per-claim coverage majority,
        # not from these counts. These feed the dashboard's precision/recall/F1.)
        def _mean(xs: list[int]) -> float | None:
            return round(sum(xs) / len(xs), 4) if xs else None

        ensemble_tp = _mean(per_judge_tp)
        ensemble_fp = _mean(per_judge_fp)
        ensemble_fn = _mean(per_judge_fn)

        # ----- Canonical score -----
        # Positives: PER-CLAIM MAJORITY VOTE. For each required claim, credit
        # it iff a strict majority of the (full) provider panel covered it.
        # score = credited / n_claims. Robust to a single lenient/harsh judge.
        # Negatives (no required claims): the agent is correct iff it raised no
        # false alarm — score = fraction of active judges that saw no FP.
        per_claim_credited: int | None = None
        per_claim_cover_votes: dict[int, int] = {}
        if n_active == 0:
            score = 0.0
        elif n_claims > 0:
            n_providers = len(provider_missed_sets)
            credited = 0
            for i in range(1, n_claims + 1):
                covered_votes = sum(1 for s in provider_missed_sets if i not in s)
                per_claim_cover_votes[i] = covered_votes
                if n_providers > 0 and covered_votes * 2 > n_providers:
                    credited += 1
            per_claim_credited = credited
            score = credited / n_claims
        else:  # negative sample
            score = (
                sum(1 for c in neg_clean_votes if c) / len(neg_clean_votes)
                if neg_clean_votes
                else 0.0
            )

        # ----- Derived classification (no LLM match/FP/miss vote) -----
        # The match/FP/miss labels are DERIVED from coverage + findings so the
        # confusion matrix / FP analysis keep working without asking the judge
        # to vote. "FP" = the agent raised a false alarm (covered nothing yet
        # reported findings); "miss" = it found nothing relevant.
        if n_claims > 0:
            # ensemble_fp is now a MEAN; treat "the agent raised a false alarm"
            # as the average rounding to >= 1 FP, so a lone stray FP from one of
            # three judges doesn't flip a clean miss into an FP.
            has_fp = (ensemble_fp or 0) >= 0.5
        else:
            has_fp = bool(neg_clean_votes) and not all(neg_clean_votes)

        if n_active == 0:
            ensemble_verdict = "error"
        elif score >= 0.999:
            ensemble_verdict = "match"
        elif score <= 0.0:
            ensemble_verdict = "FP" if has_fp else "miss"
        else:
            ensemble_verdict = "ambiguous"  # partial coverage
        fp = ensemble_verdict == "FP"

        # Label from score ONLY. A confident false alarm already shows up as
        # low coverage; we no longer hard-fail on FP (precision is tracked
        # separately via finding_fp_estimate / fp_by_category).
        if n_active == 0:
            label = "error"
        elif score >= 0.999:
            label = "pass"
        elif score > 0.0:
            label = "partial"
        else:
            label = "fail"

        # ----- Per-judge verdicts + tallies (derived, for analysis/display) --
        # Classify each active judge the same way as the ensemble, from ITS
        # coverage + FP signal, so verdict_counts / matched_count /
        # judge_agreement / per_backend[].verdict keep their shape.
        def _judge_verdict(covered: set[int], jfp: int) -> str:
            frac = (len(covered) / n_claims) if n_claims > 0 else (1.0 if jfp == 0 else 0.0)
            if frac >= 0.999:
                return "match"
            if frac <= 0.0:
                return "FP" if jfp > 0 else "miss"
            return "match"  # partial coverage still identified a real bug

        for rec in judge_recs:
            jv = _judge_verdict(rec["covered"], rec["jfp"])  # type: ignore[arg-type]
            verdict_counts[jv] += 1
            rec["entry"]["verdict"] = jv  # type: ignore[index]
            rec["entry"]["matched"] = jv == "match"  # type: ignore[index]
        matched_count = verdict_counts["match"]

        if n_active > 0:
            judge_agreement = (
                max(verdict_counts["match"], verdict_counts["FP"], verdict_counts["miss"])
                / n_active
            )
        else:
            judge_agreement = 0.0

        detail: dict[str, object] = {
            "matched_count": matched_count,
            "n_backends": n_backends,
            "n_active": n_active,
            "n_errors": verdict_counts["error"],
            "verdict_counts": verdict_counts,
            "ensemble_verdict": ensemble_verdict,
            "fp": fp,
            "judge_agreement": judge_agreement,
            "per_backend": per_backend,
            "mode": "multi-vendor-ensemble" if n_backends > 1 else "single-backend",
        }
        # Surface whether the score came from per-claim recall (any active
        # judge returned `missed`) vs the binary match-vote fallback, plus
        # the claim count, so the show layer + downstream analysis can tell
        # "2/3 claims" from "2/3 judges agreed". Only meaningful for
        # positive multi-claim samples.
        if n_claims > 0:
            detail["n_required_claims_scored"] = n_claims
            if per_claim_credited is not None:
                # Per-claim majority vote ran (>=1 provider judge).
                detail["score_basis"] = "per_claim_majority"
                detail["per_claim_credited"] = per_claim_credited
                detail["n_claim_providers"] = len(provider_missed_sets)
            elif per_judge_fn:
                detail["score_basis"] = "per_claim_recall_mean"
            else:
                detail["score_basis"] = "match_vote"
        # Surface per-finding counts only when judges actually reported them
        # (cleaner than carrying nulls into every JSONL).
        if ensemble_tp is not None:
            detail["finding_tp_estimate"] = ensemble_tp
        if ensemble_fp is not None:
            detail["finding_fp_estimate"] = ensemble_fp
        if ensemble_fn is not None:
            detail["finding_fn_estimate"] = ensemble_fn
        # False-positive category breakdown. Pick the representative active
        # judge whose FP count is closest to the ensemble median (ties → the
        # first), and surface its FP findings + a category rollup. Using one
        # judge's records (rather than merging across the ensemble) keeps the
        # per-finding list coherent and makes `fp_by_category` sum to roughly
        # `finding_fp_estimate`. Only emitted when at least one judge returned
        # a findings array — absent for legacy/stub backends.
        if per_judge_fp_findings:
            from collections import Counter as _Counter

            target = ensemble_fp if ensemble_fp is not None else 0
            rep = min(per_judge_fp_findings, key=lambda recs: abs(len(recs) - target))
            detail["fp_findings"] = [
                {
                    "title": r.get("title"),
                    "category": r.get("category"),
                    "ai_severity": r.get("ai_severity"),
                    "matched_decoy_label": r.get("matched_decoy_label"),
                }
                for r in rep
            ]
            detail["fp_by_category"] = dict(
                _Counter((r.get("category") or "uncategorized") for r in rep)
            )
        # Severity calibration ensemble. Only populated when the manifest
        # carries severity on must_identify AND at least one judge produced
        # scorable findings. Per-judge sums/avgs are surfaced for variance
        # inspection; ensemble values use median to match the other
        # judge-level aggregations in this grader (robust to one chatty
        # backend that ai_severity-floors everything).
        if per_backend_severity:
            sev_sums = [r.sum for r in per_backend_severity if r.scored > 0]
            sev_avgs = [r.avg for r in per_backend_severity if r.scored > 0]
            sev_counts = [r.scored for r in per_backend_severity if r.scored > 0]
            # Severity score (weighted ratio). `total` is identical across
            # judges (it's the manifest's max achievable), so take it from any
            # result; the per-judge numerator/ratio vary with what each judge
            # credited. Include judges that scored ≥1 finding.
            sev_weighted = [r.weighted_sum for r in per_backend_severity if r.scored > 0]
            sev_scores = [
                r.score for r in per_backend_severity if r.scored > 0 and r.score is not None
            ]
            sev_total = next((r.total for r in per_backend_severity if r.total), 0.0)

            def _median_float(xs: list[float]) -> float | None:
                if not xs:
                    return None
                s = sorted(xs)
                mid = len(s) // 2
                if len(s) % 2 == 1:
                    return s[mid]
                return (s[mid - 1] + s[mid]) / 2.0

            sev_block: dict[str, object] = {
                "per_judge_sum": [round(x, 4) for x in sev_sums],
                "per_judge_avg": [round(x, 4) for x in sev_avgs],
                "per_judge_weighted_sum": [round(x, 4) for x in sev_weighted],
                "per_judge_score": [round(x, 4) for x in sev_scores],
                "per_judge_scored_count": sev_counts,
                "n_judges_scored": len(sev_sums),
                "n_truth_claims_with_severity": len(truth_sev_map),
                # Denominator: Σ base weight over every required claim (same
                # for all judges). The headline `severity_score` = ensemble
                # numerator / total.
                "total": round(sev_total, 4),
            }
            ens_sum = _median_float(sev_sums)
            ens_avg = _median_float(sev_avgs)
            ens_score = _median_float(sev_scores)
            if ens_sum is not None:
                sev_block["ensemble_sum"] = round(ens_sum, 4)
            if ens_avg is not None:
                sev_block["ensemble_avg"] = round(ens_avg, 4)
            # The headline severity score: median of per-judge weighted ratios.
            if ens_score is not None:
                sev_block["severity_score"] = round(ens_score, 4)
            detail["severity_score"] = sev_block
        if per_judge_fp:
            detail["per_judge_fp_findings"] = per_judge_fp
        if per_judge_tp:
            detail["per_judge_tp_findings"] = per_judge_tp
        if per_judge_fn:
            detail["per_judge_fn_findings"] = per_judge_fn
        # Denominator for `bench-clear show`'s "(of N required)" text.
        if v is not None:
            detail["n_required_claims"] = len(v.must_identify)

        return GradeResult(
            mode=self.mode,
            score=score,
            label=label,  # type: ignore[arg-type]
            detail=detail,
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
        # Surface both matched + false_negatives so `bench-clear show` can
        # report per-finding counts (TP / FN) — the deterministic side of
        # the score. `matched` lists every ground-truth claim the agent
        # hit; `false_negatives` lists the ones missed.
        judge_result.detail["claim_match"] = {
            "score": cm.score,
            "label": cm.label,
            "kinds": cm.detail.get("match_kinds"),
            "matched": cm.detail.get("matched"),
            "false_negatives": cm.detail.get("false_negatives"),
            "policy": cm.detail.get("policy"),
        }
        # Calibration disagreement signals.
        # - claim_judge_agreement: cheap label equality (kept for back-compat)
        # - score_diff: continuous distance between ClaimMatch and LLM judge
        # - verdict_alignment: classifies the disagreement type so analysis
        #   can split out "ClaimMatch too strict" vs "LLM judge too generous"
        ev = judge_result.detail.get("ensemble_verdict")
        # Project ClaimMatch label → an ensemble-verdict-like class:
        # pass → match, fail → miss, partial → ambiguous.
        cm_as_ev = {"pass": "match", "fail": "miss", "partial": "ambiguous"}.get(cm.label, "miss")
        if cm_as_ev == ev:
            alignment = "agree"
        elif cm_as_ev == "match" and ev in ("miss", "FP", "ambiguous"):
            alignment = "claim_higher"  # deterministic optimistic, judge pessimistic
        elif ev == "match" and cm_as_ev in ("miss", "ambiguous"):
            alignment = "judge_higher"
        else:
            alignment = "mixed"
        judge_result.detail["claim_judge_agreement"] = cm.label == judge_result.label
        judge_result.detail["score_diff"] = round(abs(cm.score - judge_result.score), 4)
        judge_result.detail["verdict_alignment"] = alignment
        return judge_result


__all__ = [
    "ClaimMatchGrader",
    "ClaimMatchResult",
    "HybridGrader",
    "JudgeBackend",
    "RecallJudge",
]
