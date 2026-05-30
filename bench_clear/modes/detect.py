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
    "no ", "not ", "without ", "absence of ", "absent ", "free of ",
    "does not ", "doesn't ", "cannot ", "can't ", "isn't ", "no such ",
    "never ", "neither ", "none of ", "ruled out ", "false positive ",
    "false-positive ", "on review ", "on closer ", "after review ",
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


_DEFAULT_JUDGE_PROMPT = (
    Path(__file__).resolve().parent.parent.parent / "prompts" / "judge_prompt"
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
        self, backend: JudgeBackend, prompt: str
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
        # Per-claim majority inputs. `missed_indices` = 1-based claim
        # numbers this judge flagged missed; `missed_indexed_ok` is True
        # only when we have a usable index for every missed entry (so the
        # judge's covered-set can be reconstructed). Defaults: not a
        # per-claim provider until the parse below proves otherwise.
        missed_indices: list[int] = []
        missed_indexed_ok: bool = False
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
            v = parsed.get("verdict")
            if v in ("match", "FP", "miss"):
                verdict = v
                matched = verdict == "match"
            elif v == "over_credit":
                # Migration aid — judges that haven't picked up the new
                # prompt yet still get classified correctly.
                verdict = "FP"
                matched = False
            elif "matched" in parsed:
                # Legacy boolean-only response.
                matched = bool(parsed["matched"])
                verdict = "match" if matched else "miss"
            else:
                # No recognised field at all — treat as a parse error so we
                # don't silently bias the ensemble toward "miss".
                verdict = "error"
                matched = False
            rationale = str(parsed.get("rationale", ""))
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
                    findings_for_severity.append({
                        "title": title,
                        "verdict": fv,
                        "ai_severity": f.get("ai_severity"),
                        "matched_claim_label": f.get("matched_claim_label"),
                        "matched_decoy_label": f.get("matched_decoy_label"),
                    })
            # Per-finding ground-truth misses (added with the FN row
            # work). Each entry of `missed` is a ground-truth claim
            # the agent didn't address. None when the judge backend
            # didn't return the field at all (legacy / stub).
            missed_raw = parsed.get("missed")
            if isinstance(missed_raw, list):
                findings_fn = 0
                # Per-claim majority needs to know WHICH claims this judge
                # marked missed (by 1-based claim_index), not just how many.
                # `missed_indexed_ok` is True iff we could extract a valid
                # index for EVERY missed entry (empty list trivially ok) —
                # only then is this judge a reliable per-claim voter. Judges
                # that returned `missed` without indices (legacy prompt /
                # stubs) fall back to the count-based path.
                missed_indices = []
                missed_indexed_ok = True
                for m in missed_raw:
                    if not isinstance(m, dict):
                        continue
                    findings_fn += 1
                    title = str(m.get("title", "")).strip()
                    if title:
                        missed_titles.append(title[:80])
                    idx = m.get("claim_index")
                    if isinstance(idx, bool):  # bool is an int subclass — reject
                        missed_indexed_ok = False
                    elif isinstance(idx, int):
                        missed_indices.append(idx)
                    elif isinstance(idx, str) and idx.strip().isdigit():
                        missed_indices.append(int(idx.strip()))
                    else:
                        missed_indexed_ok = False
            # Detect rate-limit / network / missing-key responses that legacy
            # backends signal in the rationale rather than via an exception.
            if (
                verdict == "miss"
                and rationale
                and any(
                    tok in rationale.lower()
                    for tok in (
                        "http 429",
                        "http 5",
                        "rate-limit",
                        "rate_limit",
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
        # Per-claim majority inputs. Only forwarded when this judge gave a
        # fully-indexed `missed` array — that's the signal grade() uses to
        # decide whether the ensemble can run a per-claim vote at all.
        if missed_indexed_ok:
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
            # Build the ground-truth block. Skip Pattern line when the
            # manifest carries the placeholder "unknown" (or empty), to
            # avoid feeding noise into the judge prompt.  (Fix 9)
            #
            # Multi-claim awareness (Fix 4): when must_identify has more
            # than one claim, enumerate each so the judge sees the full
            # picture. ClaimMatch already inspects every claim; the LLM
            # judge previously only saw the top-level title/pattern/
            # description, which made the two layers incommensurate.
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
                m, why, _, _, _ = self._single_vote(backend, prompt)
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

        # Multi-vendor ensemble. Score and ensemble_verdict computation now
        # account for several earlier defects (full audit in commit message):
        #
        # - error votes (rate-limit / network / unparseable / missing-key) are
        #   excluded from the score denominator. This stops free-tier rate
        #   limits from diluting agent quality scores.  (Fix 1)
        # - ensemble_verdict is canonical; label is derived from it, NOT from
        #   the raw match ratio. Eliminates the partial+FP inconsistency.
        #   (Fix 2 / Fix 3)
        # - FP wins the ensemble only with a *strict majority* (>n_active/2).
        #   1-match-1-FP-1-miss is now "ambiguous" rather than over-counted
        #   into the FP bucket.  (Fix 5)
        # - judge_agreement_kappa is added as an explicit ensemble-internal
        #   consistency metric.  (Fix 11)
        per_backend: list[dict[str, object]] = []
        matched_count = 0
        verdict_counts = {"match": 0, "FP": 0, "miss": 0, "error": 0}
        # Per-judge per-finding counts. We collect the active (non-error)
        # judges' tp/fp counts separately so the ensemble-level estimate
        # uses the median (more stable than mean against a single chatty
        # outlier judge that enumerates many spurious findings).
        per_judge_tp: list[int] = []
        per_judge_fp: list[int] = []
        per_judge_fn: list[int] = []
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
        per_backend_score: list[float] = []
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
        truth_sev_map: dict[str, str] = (
            _sev.build_truth_severity_map(v.must_identify) if v else {}
        )
        per_backend_severity: list[_sev.SeverityScoreResult] = []
        # Live-dashboard pre-seed: mark every backend as pending so the
        # judges panel renders all rows up front rather than popping in
        # one at a time. Stays a no-op when no dashboard is wired.
        if self.dashboard is not None:
            for b in self.backends:
                model_id = getattr(b, "model_id", None) or getattr(b, "name", type(b).__name__)
                self.dashboard.update_judge(str(model_id), "pending")
        for backend in self.backends:
            model_id = getattr(backend, "model_id", None) or getattr(backend, "name", type(backend).__name__)
            if self.dashboard is not None:
                self.dashboard.update_judge(str(model_id), "running")
            m, why, name, verdict, extras = self._single_vote(backend, prompt)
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
            matched_count += 1 if m else 0
            verdict_counts[verdict] = verdict_counts.get(verdict, 0) + 1
            if verdict != "error":
                tpf = extras.get("tp_findings")
                fpf = extras.get("fp_findings")
                fnf = extras.get("fn_findings")
                if isinstance(tpf, int):
                    per_judge_tp.append(tpf)
                if isinstance(fpf, int):
                    per_judge_fp.append(fpf)
                if isinstance(fnf, int):
                    per_judge_fn.append(fnf)
                # Per-backend score for the mean-recall fallback. Prefer
                # per-claim recall from this judge's `missed` count; fall
                # back to the binary match vote when the judge didn't return
                # `missed` (legacy / stub) or there are no enumerated claims
                # (negative samples). Clamp to [0, 1].
                if isinstance(fnf, int) and n_claims > 0:
                    recall = (n_claims - fnf) / n_claims
                    per_backend_score.append(max(0.0, min(1.0, recall)))
                else:
                    per_backend_score.append(1.0 if m else 0.0)
                # Collect per-claim provider data: judges that returned a
                # fully-indexed `missed` array. Indices outside 1..n_claims
                # are dropped (defensive against judge hallucination).
                if extras.get("missed_indexed_ok") and n_claims > 0:
                    raw_idx = extras.get("missed_indices")
                    idx_list = raw_idx if isinstance(raw_idx, list) else []
                    missed_set = {
                        int(i)
                        for i in idx_list
                        if isinstance(i, int)
                        and not isinstance(i, bool)
                        and 1 <= int(i) <= n_claims
                    }
                    provider_missed_sets.append(missed_set)
        n_backends = len(self.backends)
        n_active = n_backends - verdict_counts["error"]

        # Canonical score.
        #
        # Preferred: PER-CLAIM MAJORITY VOTE. For each required claim, count
        # how many "provider" judges (those that returned a fully-indexed
        # `missed` array) left it covered; credit the claim iff a strict
        # majority of providers covered it. score = credited / n_claims.
        # This is robust to a single lenient or harsh judge — one outlier
        # can't move a claim that the majority agrees on — and mirrors the
        # majority philosophy already used for the overall verdict.
        #
        # Fallback (no provider judges, e.g. binary-only / legacy backends):
        # mean of per-backend scores over active judges, which reduces to
        # the historical `matched_count / n_active`.
        per_claim_credited: int | None = None
        if provider_missed_sets and n_claims > 0:
            n_providers = len(provider_missed_sets)
            credited = 0
            per_claim_cover_votes: dict[int, int] = {}
            for i in range(1, n_claims + 1):
                covered_votes = sum(
                    1 for s in provider_missed_sets if i not in s
                )
                per_claim_cover_votes[i] = covered_votes
                if covered_votes * 2 > n_providers:  # strict majority covered
                    credited += 1
            per_claim_credited = credited
            score = credited / n_claims
        elif n_active == 0:
            score = 0.0
        else:
            score = sum(per_backend_score) / n_active

        # Ensemble verdict by plurality over active votes only. We keep the
        # conservative tie-break (FP > miss > match) but require FP to also
        # be a strict majority of the active votes; otherwise the FP plurality
        # is downgraded to "ambiguous" so a 1/1/1 split doesn't get classified
        # as a false alarm.  (Fix 5)
        active_counts = {
            "match": verdict_counts["match"],
            "FP": verdict_counts["FP"],
            "miss": verdict_counts["miss"],
        }
        if n_active == 0:
            ensemble_verdict = "error"
        else:
            ensemble_verdict = max(
                ("match", "FP", "miss"),
                key=lambda k: (
                    active_counts[k],
                    {"FP": 2, "miss": 1, "match": 0}[k],
                ),
            )
            # Promote FP only if it is a strict majority of active votes.
            if ensemble_verdict == "FP" and active_counts["FP"] * 2 <= n_active:
                ensemble_verdict = "ambiguous"

        fp = ensemble_verdict == "FP"

        # Label is derived from the canonical `score` (ensemble mean
        # per-claim recall), with a strict-majority FP override. Deriving
        # from `score` rather than the binary ensemble_verdict makes
        # multi-claim partial coverage (e.g. 2 of 3 required claims) read
        # as `partial` instead of being forced to pass/fail, while staying
        # backward-compatible with binary-only backends (where score is
        # exactly the match ratio).  (extends Fix 2 / Fix 3)
        #
        # FP precedence: a strict-majority false alarm is always `fail`,
        # never partial — confidently naming a DIFFERENT bug is a quality
        # failure even if the agent also happened to cover a real claim.
        if ensemble_verdict == "error":  # all judges crashed; not the agent's fault
            label = "error"
        elif fp:
            label = "fail"  # explicit false alarm — never partial credit
        elif score >= 0.999:
            label = "pass"
        elif score > 0.0:
            label = "partial"
        else:
            label = "fail"

        # Judge internal consistency — Fleiss-style agreement across active
        # votes, expressed as the maximum verdict share among active votes.
        # (Lightweight kappa surrogate — full Fleiss/Cohen would need
        # additional infra; we expose `judge_agreement` here and leave the
        # heavier statistics to bench_clear.analysis.consistency.)  (Fix 11)
        if n_active > 0:
            judge_agreement = max(active_counts.values()) / n_active
        else:
            judge_agreement = 0.0

        # Per-finding aggregation across active judges. Median is more
        # stable than mean against a single chatty outlier judge that
        # over-enumerates spurious findings. None when no active judge
        # returned a `findings` array (legacy / stub backends).
        def _median_int(xs: list[int]) -> int | None:
            if not xs:
                return None
            s = sorted(xs)
            mid = len(s) // 2
            if len(s) % 2 == 1:
                return s[mid]
            return (s[mid - 1] + s[mid]) // 2  # integer median, floor

        ensemble_tp = _median_int(per_judge_tp)
        ensemble_fp = _median_int(per_judge_fp)
        ensemble_fn = _median_int(per_judge_fn)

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
                "per_judge_scored_count": sev_counts,
                "n_judges_scored": len(sev_sums),
                "n_truth_claims_with_severity": len(truth_sev_map),
            }
            ens_sum = _median_float(sev_sums)
            ens_avg = _median_float(sev_avgs)
            if ens_sum is not None:
                sev_block["ensemble_sum"] = round(ens_sum, 4)
            if ens_avg is not None:
                sev_block["ensemble_avg"] = round(ens_avg, 4)
            detail["severity_score"] = sev_block
        if per_judge_fp:
            detail["per_judge_fp_findings"] = per_judge_fp
        if per_judge_tp:
            detail["per_judge_tp_findings"] = per_judge_tp
        if per_judge_fn:
            detail["per_judge_fn_findings"] = per_judge_fn
        # The number of ground-truth claims this task required the agent
        # to find. Used by `bench-clear show` as the denominator in the
        # "(of N required)" text. Without it, show.py used to fall back
        # to ClaimMatch's matched+false_negatives total, which is None
        # under the LLM-only grader path → "(of 0 required)" even when
        # the manifest carried real claims.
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
        # Calibration disagreement signals.  (Fix 6)
        # - claim_judge_agreement: cheap label equality (kept for back-compat)
        # - score_diff: continuous distance between ClaimMatch and LLM judge
        # - verdict_alignment: classifies the disagreement type so analysis
        #   can split out "ClaimMatch too strict" vs "LLM judge too generous"
        ev = judge_result.detail.get("ensemble_verdict")
        # Project ClaimMatch label → an ensemble-verdict-like class:
        # pass → match, fail → miss, partial → ambiguous.
        cm_as_ev = {"pass": "match", "fail": "miss", "partial": "ambiguous"}.get(
            cm.label, "miss"
        )
        if cm_as_ev == ev:
            alignment = "agree"
        elif cm_as_ev == "match" and ev in ("miss", "FP", "ambiguous"):
            alignment = "claim_higher"  # deterministic optimistic, judge pessimistic
        elif ev == "match" and cm_as_ev in ("miss", "ambiguous"):
            alignment = "judge_higher"
        else:
            alignment = "mixed"
        judge_result.detail["claim_judge_agreement"] = (cm.label == judge_result.label)
        judge_result.detail["score_diff"] = round(
            abs(cm.score - judge_result.score), 4
        )
        judge_result.detail["verdict_alignment"] = alignment
        return judge_result


__all__ = [
    "ClaimMatchGrader",
    "ClaimMatchResult",
    "HybridGrader",
    "JudgeBackend",
    "RecallJudge",
]
