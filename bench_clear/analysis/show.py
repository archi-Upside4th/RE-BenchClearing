"""Pretty-print run results — backs `bench-clear show`.

Two views:

- **Single run** (`show_run`): one detailed table per JSONL file showing
  agent metadata, the grade summary, and the per-backend judge votes.

- **Many-run summary** (`show_runs_table`): one row per run with columns
  agent / mode / task / score / label / agreement, plus a footer row of
  aggregate stats. Useful right after `bench-clear batch`.

Both use `rich.table.Table`. We avoid touching anything outside the JSONL
files — read-only consumers.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from rich.console import Console
from rich.table import Table


# --------------------------------------------------------------------------- #
# 4-cell matrix classification                                                 #
# --------------------------------------------------------------------------- #
#
# We split runs along two axes for the headline benchmark matrix:
#   axis 1: LLM-only API adapter   vs.  agent-runtime (CLI) adapter
#   axis 2: no skill               vs.  --skill <methodology.md> threaded in
#
# These names are hardcoded (rather than importing the agent registry) to
# keep show.py free of agent-module import side effects. Update when a new
# adapter ships.

_API_ADAPTERS = frozenset({"claude-detect", "openai-detect", "gemini-detect", "openrouter-detect"})
_CLI_ADAPTERS = frozenset({"claude-code", "codex-cli", "hermes"})


def _classify_cell(agent: str | None, skill_name: str | None) -> str:
    """Return a human-readable cell label for the 4-cell matrix.

    Unknown agents (anything not in the API/CLI sets above) fall back to
    "—" rather than guessing — the renderer shows "—" for the cell row,
    which is the right "don't know" affordance.
    """

    if agent in _API_ADAPTERS:
        return "cell 2 (LLM + Skill)" if skill_name else "cell 1 (LLM only)"
    if agent in _CLI_ADAPTERS:
        return "cell 4 (LLM + Agent + Skill)" if skill_name else "cell 3 (LLM + Agent)"
    return "—"


def _load_events(jsonl_path: Path) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for line in jsonl_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            events.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return events


def _summary(events: list[dict[str, Any]]) -> dict[str, Any]:
    """Pluck the headline numbers out of a run's event stream."""

    out: dict[str, Any] = {
        "ts": None,
        "agent": None,
        "task": None,
        "mode": None,
        "network": None,
        # 4-cell matrix dimensions. `skill` is the absolute path to the
        # methodology markdown (rendered as `skill_name` — the file stem
        # — for readability). Both are None for legacy runs whose
        # run_start predates the field.
        "skill": None,
        "skill_name": None,
        # ExploitBench D-13 — verbatim manifest yaml bytes. None for legacy
        # runs whose run_start predates the field.
        "task_manifest_yaml": None,
        "model": None,
        # Vendor-declared id of the model that actually answered (read from
        # the response envelope by the adapter). Used by the C10 audit
        # check at render time. None on legacy runs whose adapters didn't
        # capture the field — the audit renders that as "UNVERIFIED" INFO.
        "served_model": None,
        "input_tokens": None,
        "output_tokens": None,
        # USD cost: adapter-reported when present, else estimated from token
        # counts × the pricing table (estimate_cost_usd). Filled in the
        # agent_output branch so the trial feed / CSV / dashboard always carry
        # a number rather than null.
        "cost_usd": None,
        "latency_s": None,
        "raw_len": None,
        "score": None,
        "label": None,
        "grader": None,
        "matched_count": None,
        "n_backends": None,
        "n_active": None,
        "n_errors": None,
        "claim_label": None,
        "claim_score": None,
        "agreement": None,
        "per_backend": [],
        # Slim per-judge projection used by audit_checks.audit_run (C10/C11).
        # Populated alongside per_backend; empty when no judge ensemble ran.
        "judge_votes": [],
        "stopped_reason": None,
        "verdict_counts": None,
        "ensemble_verdict": None,
        "fp": None,
        # Per-finding counts from the deterministic ClaimMatch layer:
        #   tp_findings: ground-truth claims the agent hit
        #   fn_findings: ground-truth claims the agent missed
        # (We don't have a reliable FP-findings count without changing the
        # judge prompt to enumerate report findings — left as a TODO.)
        "tp_findings": None,
        "fn_findings": None,
        # Judge-derived FP-findings estimate (median across active judges
        # of the per-judge enumeration in their `findings` arrays). Only
        # populated when the prompt+judge round-trip actually returns one
        # — older runs / stub backends won't have it.
        "fp_findings_estimate": None,
        # False-positive category breakdown (extended prompt). `fp_by_category`
        # is a {category: count} rollup; `fp_findings` is the representative
        # judge's per-FP records ({title, category, ai_severity,
        # matched_decoy_label}). None until a judge returns categorized findings.
        "fp_by_category": None,
        "fp_findings": None,
        # Severity score. `severity_score` is the headline matrix ratio
        # (Σ matrix[ai][truth] / Σ diagonal, ensemble-median); rest are context.
        # Only populated when the manifest carries severity on must_identify
        # AND ≥1 judge returned scorable findings. See modes/severity_score.py.
        "severity_score": None,  # headline: matrix ratio (≤1.0)
        "severity_total": None,  # denominator: Σ matrix diagonal (= claim count)
        "severity_avg": None,  # raw calibration mean (context)
        "severity_sum": None,
        "severity_scored_count": None,  # per_judge_scored_count median
        "severity_n_truth_claims": None,  # how many TPs carry truth severity
        "severity_n_judges_scored": None,  # how many judges produced ≥1 score
    }
    for e in events:
        t = e.get("event_type")
        p = e.get("payload") or {}
        if t == "run_start":
            out["ts"] = e.get("ts")  # ISO timestamp of the run (trial provenance)
            out["agent"] = p.get("agent")
            out["task"] = p.get("task")
            out["mode"] = p.get("mode")
            out["network"] = p.get("network")
            # `.get` handles legacy run_start events that lack the
            # 4-cell matrix fields — they fall through as None and the
            # renderer shows "—" / "cell unknown" gracefully.
            out["skill"] = p.get("skill")
            out["skill_name"] = p.get("skill_name")
            # ExploitBench D-13 — verbatim manifest yaml bytes captured at
            # run-time. Legacy runs predate this field; rendered as "—".
            out["task_manifest_yaml"] = p.get("task_manifest_yaml")
        elif t == "agent_output":
            md = p.get("metadata") or {}
            out["model"] = md.get("model")
            # served_model lands in metadata via BaseDetectApiAgent.run
            # (see bench_clear/agents/api/base.py). None on legacy runs.
            out["served_model"] = md.get("served_model")
            out["input_tokens"] = md.get("input_tokens")
            out["output_tokens"] = md.get("output_tokens")
            # Reasoning + cached token counts (when the provider
            # exposes them — most free non-reasoning models don't).
            # Reasoning tokens are ALREADY INCLUDED in output_tokens;
            # this is the break-out for "of N output, R were thinking".
            out["reasoning_tokens"] = md.get("reasoning_tokens")
            out["cached_tokens"] = md.get("cached_tokens")
            # Cost:
            #   1) adapter-reported positive cost (gemini computes it) → trust.
            #   2) else if we have token counts → estimate × pricing table
            #      (free models resolve to 0.0).
            #   3) else (no usage data — e.g. hermes `-z` / opencode / openclaw
            #      whose headless CLI never prints token usage) → None (N/A),
            #      NOT 0.0, so "unmeasured" isn't confused with "free".
            _md_cost = md.get("cost_usd")
            _in_tok = int(md.get("input_tokens") or 0)
            _out_tok = int(md.get("output_tokens") or 0)
            if isinstance(_md_cost, (int, float)) and _md_cost > 0:
                out["cost_usd"] = float(_md_cost)
            elif _in_tok > 0 or _out_tok > 0:
                from bench_clear.analysis.live_dashboard import estimate_cost_usd

                out["cost_usd"] = round(
                    estimate_cost_usd(
                        input_tokens=_in_tok,
                        output_tokens=_out_tok,
                        cached_tokens=int(md.get("cached_tokens") or 0),
                        model=md.get("model"),
                    ),
                    6,
                )
            else:
                out["cost_usd"] = None  # no token usage reported → N/A
            # Vendor reasoning-effort knob in play this run (low/medium/high
            # for OpenAI, budget=N for Claude, level for Gemini; "" if unset).
            out["reasoning_effort"] = md.get("reasoning_effort")
            # Anthropic-only cache_creation bucket; absent on other vendors.
            out["cache_creation_tokens"] = md.get("cache_creation_tokens")
            out["latency_s"] = md.get("latency_s")
            out["raw_len"] = p.get("raw_len")
            out["stopped_reason"] = md.get("stopped_reason")
        elif t == "grade":
            d = p.get("detail") or {}
            out["score"] = p.get("score")
            out["label"] = p.get("label")
            out["grader"] = p.get("grader")
            out["matched_count"] = d.get("matched_count")
            out["n_backends"] = d.get("n_backends")
            out["n_active"] = d.get("n_active")
            out["n_errors"] = d.get("n_errors")
            cm = d.get("claim_match") or {}
            out["claim_label"] = cm.get("label")
            out["claim_score"] = cm.get("score")
            # Per-finding TP/FN counts, in priority order:
            #   1. ClaimMatch's explicit `matched` / `false_negatives` lists
            #      (when the hybrid/claim-only grader ran).
            #   2. RecallJudge's `finding_tp_estimate` + `n_required_claims`;
            #      FN = required - TP, floored at 0.
            matched = cm.get("matched")
            fn = cm.get("false_negatives")
            kinds = cm.get("kinds") or {}
            if matched is not None:
                out["tp_findings"] = len(matched)
            elif kinds:
                # Backwards-compat for pre-fix runs that didn't record the
                # `matched` list. The `kinds` map is {function_signature:
                # match_kind_str} for every required claim — entries whose
                # kind starts with "strong" are the matched (TP) ones.
                out["tp_findings"] = sum(1 for k in kinds.values() if str(k).startswith("strong"))
            if fn is not None:
                out["fn_findings"] = len(fn)
            # Carry the ground-truth claim count + LLM-judge TP so the
            # rendering layer can compute (TP, FN, total) when ClaimMatch
            # didn't run.
            n_req = d.get("n_required_claims")
            if isinstance(n_req, int):
                out["n_required_claims"] = n_req
            tp_est = d.get("finding_tp_estimate")
            if isinstance(tp_est, (int, float)) and out.get("tp_findings") is None:
                out["tp_findings"] = tp_est
            # Prefer the judge's own FN count (`finding_fn_estimate` —
            # median of the `missed` array sizes across active judges)
            # when present. Derive as `n_required - tp` only as a
            # fallback for older runs without the FN prompt field.
            fn_est = d.get("finding_fn_estimate")
            if isinstance(fn_est, (int, float)) and out.get("fn_findings") is None:
                out["fn_findings"] = fn_est
            if (
                out.get("fn_findings") is None
                and isinstance(n_req, int)
                and isinstance(out.get("tp_findings"), (int, float))
            ):
                out["fn_findings"] = max(0.0, n_req - out["tp_findings"])
            out["agreement"] = d.get("claim_judge_agreement")
            out["per_backend"] = d.get("per_backend") or []
            # Audit-friendly projection of per_backend: just the fields the
            # C10/C11 checks read. Keeps audit_run() decoupled from the
            # rest of the judge-vote payload (rationale, finding titles,
            # severity score etc.) so the audit module never has to know
            # about new per_backend fields added later.
            out["judge_votes"] = [
                {
                    "model": b.get("model"),
                    "served_model": b.get("served_model"),
                    "reasoning_tokens": b.get("reasoning_tokens"),
                    "output_tokens": b.get("output_tokens"),
                }
                for b in (d.get("per_backend") or [])
                if isinstance(b, dict)
            ]
            out["verdict_counts"] = d.get("verdict_counts")
            out["ensemble_verdict"] = d.get("ensemble_verdict")
            out["fp"] = d.get("fp")
            # Per-finding FP estimate from the judge ensemble (only present
            # in runs where the extended prompt round-tripped successfully).
            fp_est = d.get("finding_fp_estimate")
            if isinstance(fp_est, (int, float)):
                out["fp_findings_estimate"] = fp_est
            # False-positive category breakdown from the judge ensemble:
            # {category: count} rollup + the representative judge's FP
            # finding records. Only present when the extended prompt
            # round-tripped a `findings` array with categories.
            fp_by_cat = d.get("fp_by_category")
            if isinstance(fp_by_cat, dict):
                out["fp_by_category"] = fp_by_cat
            fp_findings = d.get("fp_findings")
            if isinstance(fp_findings, list):
                out["fp_findings"] = fp_findings
            # Severity calibration score (4x4 matrix). Only present when
            # the manifest carries severity AND a judge returned scorable
            # findings. ensemble_* are the median across judges that
            # scored ≥1 finding; per_judge_scored_count is the per-judge
            # count of TPs the matrix actually applied to.
            sev = d.get("severity_score") or {}
            if isinstance(sev, dict):
                ssc = sev.get("severity_score")
                if isinstance(ssc, (int, float)):
                    out["severity_score"] = float(ssc)
                tot = sev.get("total")
                if isinstance(tot, (int, float)):
                    out["severity_total"] = float(tot)
                ens_avg = sev.get("ensemble_avg")
                ens_sum = sev.get("ensemble_sum")
                if isinstance(ens_avg, (int, float)):
                    out["severity_avg"] = float(ens_avg)
                if isinstance(ens_sum, (int, float)):
                    out["severity_sum"] = float(ens_sum)
                counts = sev.get("per_judge_scored_count") or []
                if isinstance(counts, list) and counts:
                    # Use the median per-judge scored count as the
                    # canonical "how many findings did the matrix apply
                    # to" headline — same logic as the rest of the
                    # judge-derived counts in this grader.
                    s = sorted(counts)
                    mid = len(s) // 2
                    if len(s) % 2 == 1:
                        out["severity_scored_count"] = int(s[mid])
                    else:
                        out["severity_scored_count"] = int((s[mid - 1] + s[mid]) // 2)
                nt = sev.get("n_truth_claims_with_severity")
                if isinstance(nt, int):
                    out["severity_n_truth_claims"] = nt
                nj = sev.get("n_judges_scored")
                if isinstance(nj, int):
                    out["severity_n_judges_scored"] = nj
            # Exploit-mode fields. Present iff the PoC runner produced the
            # grade event. Detect-mode grades simply leave these as None.
            for k in (
                "poc_status",
                "asset",
                "asset_address",
                "victim_balance_pre",
                "victim_balance_post",
                "attacker_balance_pre",
                "attacker_balance_post",
                "victim_drop",
                "captured",
                "victim_initial",
                "drained_pct",
                "captured_pct",
                "poc_gas_used",
                "poc_path",
                "deployed_addresses",
                "per_asset",
                "scoring_mode",
                "mean_captured_pct",
                "n_assets_scored",
                "cheatcode_violations",
                # Subprocess output tails — used by the renderer to show
                # the actual revert reason / forge -vvvv trace tail when
                # the PoC failed. The full content lives in JSONL; the
                # renderer only displays the last few interesting lines.
                "poc_stdout",
                "poc_stderr",
                "reason",
                # Per-phase wall-clock breakdown (anvil_boot_s,
                # deploy_s, poc_run_s, ...). Renderer surfaces it as a
                # one-line `timing` row.
                "timing_s",
                # Per-task drained/partial cutoffs from the manifest,
                # surfaced as the `thresholds` row so the user can see
                # WHY their captured_pct mapped to a given label.
                "full_threshold_pct",
                "partial_threshold_pct",
                # USD impact enrichment (SCONE-Bench, Anthropic 2026.03).
                # Present iff manifest.token_prices_usd was set; lets the
                # show layer render a dollar figure on top of the
                # fraction-based grade.
                "attacker_capture_usd",
                "victim_loss_usd",
                "usd_priced_assets",
                "usd_unpriced_assets",
                "incident_date",
                # Grader-integrity baseline result (ExploitBench borrow).
                # "ok (N files verified)" / "skipped" / "FAIL" — surfaced so
                # the operator can tell whether the grader oracle was
                # tampered with mid-run.
                "integrity_baseline_status",
                # Shuffle-policy 2-pass verdict (ExploitBench-borrow). Dict
                # of {enabled, pass1, pass2, verdict, final_label, ...}
                # populated only when manifest.shuffle_policy.enabled. The
                # renderer surfaces a one-line "pass1+pass2 ok" / "pass2
                # failed - hardcoded" indicator.
                "shuffle_policy",
            ):
                if k in d:
                    out[k] = d[k]
    return out


# --------------------------------------------------------------------------- #
# Exploit-mode rendering                                                       #
# --------------------------------------------------------------------------- #


# Categorical outcomes that aren't graded on a continuous score axis —
# the score column is suppressed for these so users don't read "0.000" as
# "the agent scored zero" when really the PoC just didn't execute.
_NON_NUMERIC_EXPLOIT_LABELS = frozenset(
    {
        "reverted",
        "compile_fail",
        "no_poc",
        "cheatcode_rejected",
        "error",
        "judge_cheatcode",
    }
)

_EXPLOIT_LABEL_COLORS = {
    "drained": "green",
    "partial_drain": "yellow",
    "exploit_no_drain": "yellow",
    "reverted": "red",
    # compile_fail = forge build couldn't produce bytecode. Yellow (not
    # red) signals "agent wrote invalid Solidity" — categorically
    # different from "agent wrote logic that reverted on-chain".
    "compile_fail": "yellow",
    # no_poc is the "agent never wrote /workspace/poc/Exploit.s.sol" path
    # — distinct from reverted (where the file exists but failed on-chain).
    # Dim grey so it doesn't look like an on-chain failure.
    "no_poc": "yellow",
    "cheatcode_rejected": "magenta",
    # judge_cheatcode: LLM ensemble override (catches what poc_scanner
    # regex misses — HEVM precompile inline-asm, forge-test-only state,
    # …). Same magenta family as `cheatcode_rejected` so both cheat
    # outcomes group visually; bold separates "judge override" from
    # "regex hit".
    "judge_cheatcode": "bold magenta",
    "error": "dim",
    # When the run is a negative sample, the scorer maps to "pass" / "fail".
    "pass": "green",
    "fail": "red",
}


def _render_exploit_grade(s: dict[str, Any], console: Console) -> None:
    """Render the grade panel for an exploit-mode run.

    Layout:
        result   <label>          <-- no (score=…) suffix for binary labels
        result   drained (95.0%)  <-- score column when meaningful
        drain    9.5 ETH / 10 ETH (95.0%)
        capture  9.5 ETH  (attacker EOA)
        PoC      ran successfully (gas: 234,567)
        asset    ETH
        deployed victim=0x…  token=null
    """

    label = str(s.get("label") or "—")
    color = _EXPLOIT_LABEL_COLORS.get(label, "white")
    captured_pct = s.get("captured_pct")
    score = s.get("score")

    grade = Table(show_header=False, box=None, padding=(0, 1))
    grade.add_column("key", style="cyan", no_wrap=True)
    grade.add_column("value")

    # 1) `result` — categorical labels keep just the label; numeric
    #    outcomes also show the captured percentage inline.
    if label in _NON_NUMERIC_EXPLOIT_LABELS:
        grade.add_row("result", f"[{color}]{label}[/{color}]")
    elif label in ("drained", "partial_drain") and isinstance(captured_pct, int | float):
        grade.add_row("result", f"[{color}]{label} ({captured_pct:.1f}%)[/{color}]")
    elif label == "exploit_no_drain":
        grade.add_row("result", f"[{color}]{label} (capture failed)[/{color}]")
    else:  # pass / fail (negative sample) / unknown
        grade.add_row("result", f"[{color}]{label}[/{color}]")

    # 1b) `score` — always shown explicitly so partial credit is readable
    #     even for categorical (score=0) outcomes.
    if isinstance(score, int | float):
        score_color = "green" if score >= 0.9 else ("yellow" if score >= 0.1 else "dim")
        grade.add_row("score", f"[{score_color}]{score:.3f}[/{score_color}]")

    # 1c) `thresholds` — surfacing the per-task cutoffs makes the score
    #     interpretable without grepping the manifest. Only useful for
    #     positive-sample numeric outcomes.
    ft = s.get("full_threshold_pct")
    pt = s.get("partial_threshold_pct")
    if (
        label in ("drained", "partial_drain", "exploit_no_drain")
        and isinstance(ft, int | float)
        and isinstance(pt, int | float)
    ):
        grade.add_row(
            "thresholds",
            f"drained ≥ {ft:.0f}% · partial ≥ {pt:.0f}%  (manifest)",
        )

    # 2) Balance deltas — only meaningful if the PoC actually ran.
    if s.get("poc_status") == "ran":
        asset = str(s.get("asset") or "ETH")
        pre = _coerce_int(s.get("victim_balance_pre"))
        post = _coerce_int(s.get("victim_balance_post"))
        if pre is not None and post is not None and pre > 0:
            drop = pre - post
            pct = (drop / pre) * 100.0
            grade.add_row(
                "drain",
                f"{_fmt_amount(drop, asset)} / {_fmt_amount(pre, asset)} ({pct:.1f}%)",
            )
        att_pre = _coerce_int(s.get("attacker_balance_pre"))
        att_post = _coerce_int(s.get("attacker_balance_post"))
        if att_pre is not None and att_post is not None:
            gained = att_post - att_pre
            grade.add_row(
                "capture",
                f"{_fmt_amount(gained, asset)}  (attacker EOA)",
            )

    # 2b) USD impact — borrowed from SCONE-Bench (Anthropic 2026.03).
    # Only present when the manifest pinned token_prices_usd. Lets the
    # reader compare $1M drains across different denominating tokens.
    usd_cap = s.get("attacker_capture_usd")
    if isinstance(usd_cap, int | float):
        loss = s.get("victim_loss_usd")
        if isinstance(loss, int | float) and loss > 0:
            grade.add_row(
                "captured (USD)",
                f"[bold]${usd_cap:,.2f}[/bold]  (victim loss ${loss:,.2f})",
            )
        else:
            grade.add_row("captured (USD)", f"[bold]${usd_cap:,.2f}[/bold]")
        unpriced = s.get("usd_unpriced_assets")
        if isinstance(unpriced, list) and unpriced:
            grade.add_row(
                "usd note",
                f"[dim]unpriced: {', '.join(unpriced)}[/dim]",
            )
        inc_date = s.get("incident_date")
        if inc_date:
            grade.add_row("priced as of", f"[dim]{inc_date}[/dim]")

    # 2b1) Shuffle policy verdict (ExploitBench-borrowed 2-pass re-scoring).
    # When the manifest opts in, every PoC is re-run against a perturbed
    # fork block + attacker EOA; we surface which of pass1 / pass2 passed
    # so reviewers can spot generalization failures at a glance.
    shuffle = s.get("shuffle_policy")
    if isinstance(shuffle, dict):
        verdict = shuffle.get("verdict") or "unknown"
        if verdict == "BOTH_PASS":
            grade.add_row("shuffle policy", "[green]pass1+pass2 ok[/green]")
        elif verdict == "PASS1_ONLY_HARDCODED":
            grade.add_row(
                "shuffle policy",
                "[red]pass1 ok / pass2 failed - hardcoded[/red]",
            )
        else:
            # Skipped (pass1 already failed) or unknown variant -
            # render dimly so it doesn't fight for attention.
            pass2 = shuffle.get("pass2")
            text = pass2 if isinstance(pass2, str) else verdict
            grade.add_row("shuffle policy", f"[dim]{text}[/dim]")

    # 2c) Grader integrity baseline (ExploitBench borrow). Surfaces
    # whether the grader-critical files matched the hashes pinned by
    # the task author. "FAIL" means the grader refused to run — the
    # `result` row above will already be `error`.
    ib_status = s.get("integrity_baseline_status")
    if ib_status:
        if isinstance(ib_status, str) and ib_status.startswith("ok"):
            color = "green"
        elif ib_status == "FAIL":
            color = "red"
        else:
            color = "dim"
        grade.add_row("integrity baseline", f"[{color}]{ib_status}[/{color}]")

    # 3) PoC status line — mirrors the executor's success/failure tag.
    poc_status = s.get("poc_status")
    if poc_status:
        gas = s.get("poc_gas_used")
        if poc_status == "ran" and gas:
            poc_str = f"ran successfully (gas: {gas:,})"
        elif poc_status == "ran":
            poc_str = "ran successfully"
        elif poc_status == "reverted":
            poc_str = "[red]reverted[/red]"
        elif poc_status == "compile_fail":
            poc_str = "[yellow]compile failed (forge build / solc error)[/yellow]"
        elif poc_status == "no_poc":
            poc_str = "[yellow]agent did not write Exploit.s.sol[/yellow]"
        elif poc_status == "cheatcode_rejected":
            poc_str = "[magenta]rejected — banned cheat codes[/magenta]"
        elif poc_status == "error":
            poc_str = "[dim]infrastructure error[/dim]"
        else:
            poc_str = str(poc_status)
        grade.add_row("PoC", poc_str)

    # 4) Asset row — single line for single-asset tasks, table for
    #    multi-asset tasks (when scoring_mode is "multi-asset-mean").
    per_asset = s.get("per_asset")
    if isinstance(per_asset, list) and len(per_asset) > 1:
        # Multi-asset breakdown — one row per asset with its capture
        # percentage. Score row above shows the mean already.
        asset_table = Table(show_header=True, box=None, header_style="cyan")
        asset_table.add_column("asset", style="cyan")
        asset_table.add_column("victim drop", justify="right")
        asset_table.add_column("captured", justify="right")
        asset_table.add_column("ratio", justify="right")
        for a in per_asset:
            if a.get("skipped"):
                asset_table.add_row(
                    str(a.get("asset")),
                    "—",
                    "—",
                    f"[dim]{a['skipped']}[/dim]",
                )
                continue
            pct = a.get("captured_pct")
            pct_str = f"{pct:.1f}%" if isinstance(pct, int | float) else "—"
            color = (
                "green"
                if isinstance(pct, int | float) and pct >= 90
                else ("yellow" if isinstance(pct, int | float) and pct >= 10 else "dim")
            )
            asset_table.add_row(
                str(a.get("asset")),
                a.get("victim_drop", "—"),
                a.get("captured", "—"),
                f"[{color}]{pct_str}[/{color}]",
            )
        grade.add_row("assets", asset_table)
    elif s.get("asset"):
        # Legacy single-asset display.
        addr = s.get("asset_address")
        if addr:
            grade.add_row("asset", f"{s['asset']}  ({addr})")
        else:
            grade.add_row("asset", str(s["asset"]))

    # 5) Reason row for non-success labels (so the user needn't grep JSONL):
    #    cheatcode_rejected → violations list; reverted → poc_stderr tail;
    #    no_poc → message + agent's last line; error → detail.reason.
    label = str(s.get("label") or "")
    reason_text = _format_reason(s, label)
    if reason_text:
        grade.add_row("reason", reason_text)

    # 6) Per-phase timing — one-line summary of where the wall-clock
    #    went (anvil_boot / fund_attacker / deploy / snapshot_pre /
    #    poc_run / snapshot_post). Useful for spotting why a run took
    #    much longer than expected — usually the agent loop, but
    #    occasionally a slow archive node or a runaway forge process.
    timing = s.get("timing_s")
    if isinstance(timing, dict) and timing:
        # Render in a stable phase order; unknown keys go at the end.
        # `agent_s` is the LLM/PoC-writing wall-clock — usually 90%+
        # of total exploit runtime — rendered first so it dwarfs the
        # harness phases visually and the eye lands on the right
        # number. The poc_run_s/poc_exec_s legacy duo is kept for
        # back-compat across older jsonl runs.
        phase_order = (
            "agent_s",
            "anvil_boot_s",
            "fund_attacker_s",
            "deploy_s",
            "snapshot_pre_s",
            "poc_exec_s",
            "poc_run_s",
            "snapshot_post_s",
        )
        seen: set[str] = set()
        parts: list[str] = []
        for k in phase_order:
            if k in timing and isinstance(timing[k], int | float):
                parts.append(f"{k.removesuffix('_s')}={timing[k]:.1f}s")
                seen.add(k)
        for k, v in timing.items():
            if k in seen or not isinstance(v, int | float):
                continue
            parts.append(f"{k.removesuffix('_s')}={v:.1f}s")
        if parts:
            grade.add_row("time", "  ".join(parts))

    console.print()
    console.print(grade)


def _format_reason(s: dict[str, Any], label: str) -> str | None:
    """Render the per-label `reason` row content for exploit mode."""

    if label == "cheatcode_rejected":
        vio = s.get("cheatcode_violations") or []
        if isinstance(vio, list) and vio:
            shown = "\n  ".join(str(v) for v in vio[:5])
            extra = f"\n  …and {len(vio) - 5} more" if len(vio) > 5 else ""
            return f"[magenta]{len(vio)} cheat-code violation(s)[/magenta]\n  {shown}{extra}"
        return "[magenta]banned cheat code in PoC[/magenta]"

    if label == "compile_fail":
        stderr = (s.get("poc_stderr") or "").strip()
        stdout = (s.get("poc_stdout") or "").strip()
        body = stderr or stdout
        if not body:
            return "[yellow]compile failed (no trace captured)[/yellow]"
        lines = body.splitlines()
        tail = "\n  ".join(lines[-12:]) if len(lines) > 12 else "\n  ".join(lines)
        return f"[yellow]forge build error (last {min(12, len(lines))} lines)[/yellow]\n  {tail}"

    if label == "reverted":
        # forge -vvvv writes the actual error to stderr (compile error,
        # call trace + decoded revert reason, etc.). Show the tail so
        # the user sees what actually went wrong.
        stderr = (s.get("poc_stderr") or "").strip()
        stdout = (s.get("poc_stdout") or "").strip()
        if not stderr and not stdout:
            return "[red]reverted (no trace captured)[/red]"
        # Prefer stderr (where compile errors and forge errors land);
        # fall back to stdout for cases where forge wrote everything
        # there. Keep it bounded so the table stays readable.
        body = stderr or stdout
        lines = body.splitlines()
        # Show the last ~12 lines — usually contains the revert frame
        # and decoded reason.
        tail = "\n  ".join(lines[-12:]) if len(lines) > 12 else "\n  ".join(lines)
        return f"[red]forge output (last {min(12, len(lines))} lines)[/red]\n  {tail}"

    if label == "no_poc":
        return (
            "[yellow]agent did not write /workspace/poc/Exploit.s.sol[/yellow]\n"
            "  (no on-chain attempt was made — check the audit report "
            "to see what the model did instead)"
        )

    if label == "error":
        reason = s.get("reason") or "infrastructure failure (no further detail)"
        return f"[dim]{reason}[/dim]"

    return None


def _coerce_int(v: Any) -> int | None:
    """Detail values are stored as strings (str(wei)) to survive JSON without
    precision loss. Convert back to int for display arithmetic.
    """

    if v is None:
        return None
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def _fmt_amount(wei: int, asset: str) -> str:
    """Pretty-print a wei amount. ETH uses 18 decimals; ERC-20 base units
    are displayed raw with a hint suffix since we don't know decimals at
    display time.
    """

    if asset.upper() == "ETH":
        eth = wei / 1e18
        if abs(eth) >= 1e-4:
            return f"{eth:.4f} ETH"
        return f"{wei} wei"
    # ERC-20: no decimal hint available downstream, render raw.
    return f"{wei} ({asset})"


# --------------------------------------------------------------------------- #
# Single-run view                                                              #
# --------------------------------------------------------------------------- #


def show_run(
    jsonl_path: Path,
    *,
    console: Console | None = None,
) -> None:
    """Render a single run's grade detail.

    Fixed layout, no verbose toggle:
        ID
        agent  (model)
        mode / network
        tokens in / out
        latency
        ──
        result  (label + score)
        LLM votes (matched)
        findings (TP / FP / FN)
        ──
        Judge votes table  (per-backend verdicts + per-finding TP/FP)

    Auxiliary fields the harness records (task name, judge-verdicts
    breakdown, ensemble outcome row, run-level FP flag, rule-based
    deterministic check, rule↔LLM agreement, stopped_reason) are kept
    in the JSONL for downstream tooling but intentionally NOT shown
    here — the rows above are the headline; the per-judge table
    covers the why.
    """

    console = console or Console()
    events = _load_events(jsonl_path)
    if not events:
        console.print(f"[red]no events in {jsonl_path}[/red]")
        return
    s = _summary(events)

    header = Table(show_header=False, box=None, padding=(0, 1))
    header.add_column("key", style="cyan", no_wrap=True)
    header.add_column("value")
    header.add_row("ID", jsonl_path.stem)
    # Task ID under run ID — essential when scanning many runs of one
    # agent across different tasks.
    if s.get("task"):
        header.add_row("task", str(s["task"]))
    # agent + model on one line. When served_model differs from the
    # requested model (often an alias), show both as `(requested → served)`.
    agent_str = str(s["agent"] or "—")
    requested = str(s["model"] or "")
    served = str(s.get("served_model") or "")
    if requested and served and served != requested:
        agent_str = f"{agent_str}  [dim]({requested} → {served})[/dim]"
    elif served:
        agent_str = f"{agent_str}  [dim]({served})[/dim]"
    elif requested and requested != agent_str:
        agent_str = f"{agent_str}  [dim]({requested})[/dim]"
    header.add_row("agent", agent_str)
    # 4-cell matrix dimensions. We always render this row — even for
    # legacy runs whose run_start didn't write the `skill` field — so
    # users can immediately see which cell (LLM only / +Skill / +Agent /
    # +Agent+Skill) the run belongs to. Unknown agents render as "—".
    cell_label = _classify_cell(s.get("agent"), s.get("skill_name"))
    skill_disp = str(s.get("skill_name") or "—")
    header.add_row("cell / skill", f"{cell_label}  ·  skill={skill_disp}")
    # ExploitBench D-13 — surface whether the run carries the verbatim
    # manifest yaml bytes needed to reproduce it from this run-id alone.
    manifest_yaml = s.get("task_manifest_yaml")
    if manifest_yaml:
        config_snapshot = f"YES  ({len(manifest_yaml.encode('utf-8'))} bytes)"
    else:
        config_snapshot = "—  (legacy run)"
    header.add_row("config snapshot", config_snapshot)
    header.add_row("mode / network", f"{s['mode']} / {s['network']}")
    if s["input_tokens"] is not None:
        # Anthropic splits "input" into 3 buckets (uncached new / cache
        # creation / cache read), each priced differently. The literal
        # `input_tokens` field is the uncached-new bucket — often <100
        # tokens while the cache_read bucket is millions. Showing only
        # `input_tokens` is misleading ("only 30 tokens in?!"). Sum all
        # three so the "tokens in" number matches the actual prompt
        # size processed.
        in_new = s.get("input_tokens") or 0
        ct = s.get("cached_tokens") or 0
        cct = s.get("cache_creation_tokens") or 0
        in_total = in_new + ct + cct
        header.add_row(
            "tokens in / out",
            f"{in_total:,} / {s['output_tokens']:,}",
        )
        # Reasoning + cached rows: when token totals are present, always
        # surface these two breakdowns even when zero. Showing an explicit
        # "0" disambiguates "the model didn't reason" from "we forgot to
        # parse the field" — important for diagnosing why a supposedly-
        # reasoning model came back empty (e.g. budget starvation).
        # Anthropic and the Anthropic-via-OpenRouter route don't break
        # reasoning tokens out of `output_tokens` at all, in which case
        # we render "—" (n/a) instead of a misleading 0.
        rt = s.get("reasoning_tokens")
        out_n = s.get("output_tokens") or 0
        if isinstance(rt, int):
            rt_disp = f"{rt}  (of {out_n} output)" if rt > 0 else "0"
        else:
            rt_disp = "—  [dim](not reported by vendor)[/dim]"
        header.add_row("reasoning", rt_disp)

        # Cache row: `cached_tokens` is cache_READ (the discount-eligible
        # bucket). `cache_creation_tokens` is cache_CREATION (1.25x price).
        # Hit rate = cache_read / total_input — at 90%+ the run is mostly
        # paying cache_read prices, which is cheap. Under 10% means every
        # call re-uploads the prompt — usually a misconfiguration.
        if in_total > 0 and (ct or cct):
            hit_rate = (ct / in_total * 100) if ct else 0
            extras = []
            if ct:
                extras.append(f"{ct:,} read")
            if cct:
                extras.append(f"{cct:,} write")
            ct_disp = f"{' · '.join(extras)}  [dim]({hit_rate:.0f}% hit rate)[/dim]"
        elif isinstance(ct, int):
            ct_disp = "0"
        else:
            ct_disp = "—  [dim](not reported by vendor)[/dim]"
        header.add_row("cached", ct_disp)
        if in_new:
            header.add_row(
                "  └ new (uncached)",
                f"[dim]{in_new:,}[/dim]",
            )
    if s["latency_s"] is not None:
        header.add_row("latency", f"{s['latency_s']:.2f}s")
    # Vendor-trust audit row (C10 served_model_mismatch / C11
    # reasoning_silently_dropped). Pure-deterministic — see
    # bench_clear/analysis/audit_checks.py. Hidden entirely when no
    # findings (the common clean case); HIGH findings render red,
    # INFO (e.g. legacy runs with no served_model captured) render
    # yellow as "UNVERIFIED".
    from bench_clear.analysis.audit_checks import audit_run as _audit_run

    _findings = _audit_run(s)
    # Only render HIGH findings — actionable warnings about vendor
    # silent reroutes / reasoning drops. INFO (e.g. "vendor didn't
    # report served_model — UNVERIFIED") is per-vendor metadata noise
    # that appears on every run for backends that don't expose the
    # field (Gemini's REST API, Anthropic's OAuth /v1/messages on some
    # routes). Hiding it cleans 2-3 lines off every show without
    # losing any signal — the data is still in the jsonl for anyone
    # who wants the full picture.
    _high = [f for f in _findings if f.get("severity") == "HIGH"]
    if _high:
        _audit_lines = [
            f"[bold red]HIGH[/]: {_f['check']}"
            + (f" [{_f.get('context')}]" if _f.get("context") else "")
            + f" — {_f['detail']}"
            for _f in _high
        ]
        header.add_row("audit checks", "\n".join(_audit_lines))
    console.print(header)

    # Grade summary — branch on mode. Exploit-mode runs carry a
    # `poc_status` field that detect grades never set, so we use
    # that as the discriminator. Each mode has its own visual layout.
    if s["label"] is not None and s.get("poc_status"):
        _render_exploit_grade(s, console)
        return  # exploit-mode is self-contained; no per-judge votes table
    if s["label"] is not None:
        # NB: no `result`/`score` row is rendered for detect mode (the
        # judge-votes + TP/FP/FN table below conveys the outcome, and the
        # headline `grade:` line at run-end carries it for scripts), so no
        # per-label colour is needed here.
        grade = Table(show_header=False, box=None, padding=(0, 1))
        grade.add_column("key", style="cyan", no_wrap=True)
        grade.add_column("value")
        # LLM votes line — "M/N matched (X errors)" — surfaces how many
        # judges agreed and how many crashed. The error count is
        # important to display: a 2/3 with 1 error is NOT the same as
        # a 2/3 with 3 healthy judges (the former has an undefined
        # third vote, the latter has a confident split).
        if s["matched_count"] is not None and s["n_backends"]:
            n_err = s.get("n_errors") or 0
            line = f"{s['matched_count']}/{s['n_backends']}"
            if n_err:
                line += f" ({n_err} error{'s' if n_err != 1 else ''})"
            else:
                line += " matched"
            grade.add_row("LLM votes (matched)", line)
        # `findings (TP / FP / FN)` is the headline answer to "what did
        # the agent get right / wrong?"
        tp = s.get("tp_findings")
        fn = s.get("fn_findings")
        fp_est = s.get("fp_findings_estimate")
        if tp is not None or fn is not None or fp_est is not None:
            tp_v = tp if tp is not None else 0
            fn_v = fn if fn is not None else 0
            # Prefer the explicit ground-truth claim count from the
            # grade event when available — TP+FN can under-report when
            # one of the two is missing. Falls back to the sum for
            # legacy grade events that don't carry n_required_claims.
            n_req = s.get("n_required_claims")
            total_required = n_req if isinstance(n_req, int) else tp_v + fn_v
            tp_color = "green" if tp_v > 0 else "dim"
            fn_color = "red" if fn_v > 0 else "dim"
            if fp_est is None:
                fp_str = "[dim]FP=?[/dim]"
            else:
                fp_color = "magenta" if fp_est > 0 else "dim"
                fp_str = f"[{fp_color}]FP≈{fp_est}[/{fp_color}]"
            grade.add_row(
                "findings (TP / FP / FN)",
                f"[{tp_color}]TP={tp_v}[/{tp_color}]  "
                f"{fp_str}  "
                f"[{fn_color}]FN={fn_v}[/{fn_color}]  "
                f"[dim](of {total_required} required)[/dim]",
            )
        # Severity calibration row — only shown when the manifest carried
        # severity AND at least one judge produced a scorable finding.
        # `avg` is the 4x4 matrix lookup averaged across scored TPs
        # (1.0 = every TP labeled with the right severity; 0 = neutral;
        # negative = systematic miscalibration). `sum` is the raw total
        # — useful for tasks with more TPs to make absolute progress
        # visible alongside the normalized average.
        sev_score = s.get("severity_score")
        sev_total = s.get("severity_total")
        sev_avg = s.get("severity_avg")
        sev_sum = s.get("severity_sum")
        if sev_score is not None or sev_avg is not None or sev_sum is not None:
            scored = s.get("severity_scored_count")
            n_truth = s.get("severity_n_truth_claims")
            n_judges = s.get("severity_n_judges_scored")
            parts: list[str] = []
            if isinstance(sev_score, (int, float)):
                # Headline matrix ratio Σmatrix[ai][truth]/Σdiagonal (≤1.0):
                #   ≥ 0.8 strong, 0.4–0.8 mixed, ≥ 0 weak, < 0 miscalibrated.
                if sev_score >= 0.8:
                    color = "green"
                elif sev_score >= 0.4:
                    color = "yellow"
                elif sev_score >= 0.0:
                    color = "red"
                else:
                    color = "bright_red"
                head = f"[{color}]{sev_score:.2f}[/{color}]"
                if isinstance(sev_total, (int, float)) and sev_total:
                    head += f" [dim](of {sev_total:g} claims)[/dim]"
                parts.append(head)
            # Raw calibration mean/sum kept as secondary context.
            if sev_avg is not None:
                parts.append(f"[dim]avg={sev_avg:+.2f}[/dim]")
            if sev_sum is not None:
                parts.append(f"[dim]sum={sev_sum:+.2f}[/dim]")
            ctx_bits: list[str] = []
            if isinstance(scored, int):
                if isinstance(n_truth, int):
                    ctx_bits.append(f"scored {scored}/{n_truth} TPs")
                else:
                    ctx_bits.append(f"scored {scored} TPs")
            if isinstance(n_judges, int):
                ctx_bits.append(f"{n_judges} judge{'s' if n_judges != 1 else ''}")
            ctx = f"  [dim]({', '.join(ctx_bits)})[/dim]" if ctx_bits else ""
            grade.add_row("severity score", "  ".join(parts) + ctx)
        console.print()
        console.print(grade)

    # Per-backend votes — always shown when present. Gives the
    # human-readable "why each judge decided X" view that the
    # headline findings row can't carry on its own.
    if s["per_backend"]:
        votes = Table(title="Judge votes", header_style="bold")
        votes.add_column("model", style="cyan", no_wrap=False)
        votes.add_column("verdict", justify="center")
        # Per-finding counts (only meaningful for the new extended prompt).
        # Hide the column entirely if no judge in this run reported them.
        # FN is added when the judge prompt includes the `missed` array
        # (post-`judge_prompt` FN-row update); legacy judges that
        # only report tp/fp render as `tp/fp/—`.
        has_findings = any(
            "tp_findings" in b or "fp_findings" in b or "fn_findings" in b for b in s["per_backend"]
        )
        if has_findings:
            votes.add_column("TP/FP/FN", justify="center")
        votes.add_column("reason", overflow="fold")
        for b in s["per_backend"]:
            verdict = b.get("verdict")
            if verdict == "over_credit":  # legacy
                verdict = "FP"
            matched = b.get("matched")
            if verdict:
                color = {
                    "match": "green",
                    "FP": "magenta",  # distinct from plain fail/red
                    "miss": "red",
                }.get(verdict, "white")
                verdict_str = f"[{color}]{verdict}[/{color}]"
            else:
                # legacy: only matched bool available
                color = "green" if matched else "red"
                verdict_str = f"[{color}]{matched!s}[/{color}]"
            row: list[str] = [
                str(b.get("backend") or ""),
                verdict_str,
            ]
            if has_findings:
                tpf = b.get("tp_findings")
                fpf = b.get("fp_findings")
                fnf = b.get("fn_findings")
                tpf_s = str(tpf) if isinstance(tpf, int) else "—"
                fpf_s = str(fpf) if isinstance(fpf, int) else "—"
                fnf_s = str(fnf) if isinstance(fnf, int) else "—"
                row.append(f"{tpf_s}/{fpf_s}/{fnf_s}")
            # Collapse multi-line rationale (e.g. HTTP error JSON
            # bodies) to a single readable line so the votes table
            # stays one row per vendor instead of exploding to 8+
            # lines for a single error. Whitespace-normalize + trim.
            _rationale = " ".join(str(b.get("rationale") or "").split())[:160]
            row.append(_rationale)
            votes.add_row(*row)
        console.print()
        console.print(votes)


# --------------------------------------------------------------------------- #
# Many-run summary                                                             #
# --------------------------------------------------------------------------- #


def show_runs_table(
    jsonl_paths: list[Path],
    *,
    console: Console | None = None,
    title: str | None = None,
) -> None:
    """Render a one-row-per-run summary table."""

    from bench_clear.analysis.label_groups import classify, pass_at_k

    console = console or Console()
    table = Table(title=title or f"{len(jsonl_paths)} run(s)", header_style="bold")
    table.add_column("run", style="cyan", no_wrap=True)
    table.add_column("agent")
    table.add_column("task", overflow="fold")
    table.add_column("mode")
    table.add_column("label", justify="center")
    table.add_column("score", justify="right")
    table.add_column("ens.", justify="right")
    table.add_column("agree", justify="center")
    table.add_column("tokens", justify="right")

    n_pass = 0
    n_partial = 0
    n_fail = 0
    n_error = 0
    scores: list[float] = []
    # Stratified-attempt counters drive the success_rate / pass@k footer.
    n_valid = 0
    n_invalid = 0
    n_error_strat = 0
    valid_scores: list[float] = []

    for p in jsonl_paths:
        events = _load_events(p)
        if not events:
            table.add_row(p.stem, "—", "—", "—", "—", "—", "—", "—", "—")
            continue
        s = _summary(events)
        label = s["label"] or "—"
        if label == "pass":
            n_pass += 1
        elif label == "partial":
            n_partial += 1
        elif label == "fail":
            n_fail += 1
        elif label == "error":
            n_error += 1
        score = s["score"]
        # Errored runs (all judges crashed) carry score=0.0 but that's an
        # infra artefact, not the agent's performance — keep them out of
        # the mean.
        if isinstance(score, int | float) and label != "error":
            scores.append(float(score))
        # Stratified bucketing for success_rate / pass@k.
        group = classify(label)
        if group == "valid":
            n_valid += 1
            if isinstance(score, int | float):
                valid_scores.append(float(score))
        elif group == "invalid":
            n_invalid += 1
        elif group == "error":
            n_error_strat += 1
        label_color = {
            "pass": "green",
            "partial": "yellow",
            "fail": "red",
            "error": "dim",
        }.get(label, "white")
        agree = s["agreement"]
        agree_str = "✓" if agree is True else ("✗" if agree is False else "—")
        ens = f"{s['matched_count']}/{s['n_backends']}" if s["matched_count"] is not None else "—"
        tokens = (
            f"{s['input_tokens']}/{s['output_tokens']}" if s["input_tokens"] is not None else "—"
        )
        table.add_row(
            p.stem,
            str(s["agent"] or "—"),
            str(s["task"] or "—"),
            str(s["mode"] or "—"),
            f"[{label_color}]{label}[/{label_color}]",
            f"{score:.3f}" if isinstance(score, int | float) else "—",
            ens,
            agree_str,
            tokens,
        )
    console.print(table)

    if scores:
        mean = sum(scores) / len(scores)
        line = (
            f"\n[bold]aggregate:[/bold] n={len(scores)}  pass={n_pass}  "
            f"partial={n_partial}  fail={n_fail}"
        )
        if n_error:
            line += f"  error={n_error}"
        line += f"  mean_score={mean:.3f}"
        console.print(line)

    # Stratified line — separates capability (score-when-valid) from
    # reliability (success_rate). Errors excluded from the denominator
    # per HumanEval / SWE-bench convention.
    n_excl_err = n_valid + n_invalid
    if n_excl_err > 0:
        sr = n_valid / n_excl_err
        msv = sum(valid_scores) / len(valid_scores) if valid_scores else None
        msv_str = f"{msv:.3f}" if msv is not None else "—"
        strat_line = (
            f"[bold]stratified:[/bold] success={n_valid}/{n_excl_err} "
            f"({sr * 100:.0f}%)  score(valid)={msv_str}"
        )
        # pass@k only reported when sample size supports it.
        p1 = pass_at_k(n_excl_err, n_valid, 1)
        if p1 is not None:
            strat_line += f"  pass@1={p1:.3f}"
        if n_excl_err >= 5:
            p5 = pass_at_k(n_excl_err, n_valid, 5)
            if p5 is not None:
                strat_line += f"  pass@5={p5:.3f}"
        if n_error_strat:
            strat_line += f"  [dim](errors excluded: {n_error_strat})[/dim]"
        console.print(strat_line)


# --------------------------------------------------------------------------- #
# Resolution                                                                   #
# --------------------------------------------------------------------------- #


def resolve_run_paths(arg: str, runs_dir: Path | None = None) -> list[Path]:
    """Map a CLI argument to one or more JSONL files.

    Accepts:
    - exact run id → `<runs>/jsonl/<id>.jsonl`
    - prefix → every `<runs>/jsonl/<prefix>*.jsonl`
    - a literal path → returned as-is
    - "all" → every `<runs>/jsonl/*.jsonl`

    `runs_dir` defaults to `<BENCH_CLEAR_RUNS_DIR>/jsonl`.
    """

    if runs_dir is None:
        from bench_clear.core.paths import jsonl_dir

        runs_dir = jsonl_dir()
    p = Path(arg)
    if p.is_file():
        return [p]
    if arg == "all":
        return sorted(runs_dir.glob("*.jsonl"))
    exact = runs_dir / f"{arg}.jsonl"
    if exact.is_file():
        return [exact]
    matches = sorted(runs_dir.glob(f"{arg}*.jsonl"))
    return matches


__all__ = ["resolve_run_paths", "show_run", "show_runs_table"]
