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
        "agent": None,
        "task": None,
        "mode": None,
        "network": None,
        "model": None,
        "input_tokens": None,
        "output_tokens": None,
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
    }
    for e in events:
        t = e.get("event_type")
        p = e.get("payload") or {}
        if t == "run_start":
            out["agent"] = p.get("agent")
            out["task"] = p.get("task")
            out["mode"] = p.get("mode")
            out["network"] = p.get("network")
        elif t == "agent_output":
            md = p.get("metadata") or {}
            out["model"] = md.get("model")
            out["input_tokens"] = md.get("input_tokens")
            out["output_tokens"] = md.get("output_tokens")
            # Reasoning + cached token counts (when the provider
            # exposes them — most free non-reasoning models don't).
            # Reasoning tokens are ALREADY INCLUDED in output_tokens;
            # this is the break-out for "of N output, R were thinking".
            out["reasoning_tokens"] = md.get("reasoning_tokens")
            out["cached_tokens"] = md.get("cached_tokens")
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
            # Per-finding TP/FN counts. Two sources, in priority order:
            #
            #   1. ClaimMatch (deterministic) emits explicit `matched` /
            #      `false_negatives` lists when the hybrid / claim-only
            #      grader runs. We use them when present.
            #   2. RecallJudge (LLM-only, the new default) emits
            #      `finding_tp_estimate` (median across judges of
            #      report-findings-that-hit-ground-truth) and
            #      `n_required_claims` (manifest count). FN is the
            #      complement: required - TP, floored at 0.
            #
            # Without (2), the LLM-only path reported "TP=0  FN=0
            # (of 0 required)" even when the manifest had real claims.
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
                out["tp_findings"] = sum(
                    1 for k in kinds.values() if str(k).startswith("strong")
                )
            if fn is not None:
                out["fn_findings"] = len(fn)
            # Carry the ground-truth claim count + LLM-judge TP so the
            # rendering layer can compute (TP, FN, total) when ClaimMatch
            # didn't run.
            n_req = d.get("n_required_claims")
            if isinstance(n_req, int):
                out["n_required_claims"] = n_req
            tp_est = d.get("finding_tp_estimate")
            if isinstance(tp_est, int) and out.get("tp_findings") is None:
                out["tp_findings"] = tp_est
            # Prefer the judge's own FN count (`finding_fn_estimate` —
            # median of the `missed` array sizes across active judges)
            # when present. Derive as `n_required - tp` only as a
            # fallback for older runs without the FN prompt field.
            fn_est = d.get("finding_fn_estimate")
            if isinstance(fn_est, int) and out.get("fn_findings") is None:
                out["fn_findings"] = fn_est
            if (
                out.get("fn_findings") is None
                and isinstance(n_req, int)
                and isinstance(out.get("tp_findings"), int)
            ):
                out["fn_findings"] = max(0, n_req - out["tp_findings"])
            out["agreement"] = d.get("claim_judge_agreement")
            out["per_backend"] = d.get("per_backend") or []
            out["verdict_counts"] = d.get("verdict_counts")
            out["ensemble_verdict"] = d.get("ensemble_verdict")
            out["fp"] = d.get("fp")
            # Per-finding FP estimate from the judge ensemble (only present
            # in runs where the extended prompt round-tripped successfully).
            fp_est = d.get("finding_fp_estimate")
            if isinstance(fp_est, int):
                out["fp_findings_estimate"] = fp_est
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
    {"reverted", "no_poc", "cheatcode_rejected", "error"}
)

_EXPLOIT_LABEL_COLORS = {
    "drained": "green",
    "partial_drain": "yellow",
    "exploit_no_drain": "yellow",
    "reverted": "red",
    # no_poc is the "agent never wrote /workspace/poc/Exploit.s.sol" path
    # — distinct from reverted (where the file exists but failed on-chain).
    # Dim grey so it doesn't look like an on-chain failure.
    "no_poc": "yellow",
    "cheatcode_rejected": "magenta",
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
        grade.add_row(
            "result", f"[{color}]{label} ({captured_pct:.1f}%)[/{color}]"
        )
    elif label == "exploit_no_drain":
        grade.add_row(
            "result", f"[{color}]{label} (capture failed)[/{color}]"
        )
    else:  # pass / fail (negative sample) / unknown
        grade.add_row("result", f"[{color}]{label}[/{color}]")

    # 1b) `score` — always shown explicitly. Detect-mode encodes the
    #     score inside the result row already, but exploit mode used to
    #     hide score=0 for categorical outcomes and that made "did this
    #     run get partial credit?" hard to read at a glance.
    if isinstance(score, int | float):
        score_color = "green" if score >= 0.9 else (
            "yellow" if score >= 0.1 else "dim"
        )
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
                f"{_fmt_amount(drop, asset)} / {_fmt_amount(pre, asset)} "
                f"({pct:.1f}%)",
            )
        att_pre = _coerce_int(s.get("attacker_balance_pre"))
        att_post = _coerce_int(s.get("attacker_balance_post"))
        if att_pre is not None and att_post is not None:
            gained = att_post - att_pre
            grade.add_row(
                "capture",
                f"{_fmt_amount(gained, asset)}  (attacker EOA)",
            )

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
        elif poc_status == "no_poc":
            poc_str = (
                "[yellow]agent did not write Exploit.s.sol[/yellow]"
            )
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
                    "—", "—",
                    f"[dim]{a['skipped']}[/dim]",
                )
                continue
            pct = a.get("captured_pct")
            pct_str = f"{pct:.1f}%" if isinstance(pct, int | float) else "—"
            color = "green" if isinstance(pct, int | float) and pct >= 90 else (
                "yellow" if isinstance(pct, int | float) and pct >= 10 else "dim"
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

    # 5) Reason — analogous to per-judge rationales in detect mode. For
    #    every non-success label we surface the *why* so the user
    #    doesn't have to grep the JSONL. Sources by label:
    #
    #      cheatcode_rejected → cheatcode_violations list
    #      reverted           → poc_stderr tail (forge -vvvv trace)
    #      no_poc             → fixed message + agent's last line
    #      error              → grade.detail.reason
    #      drained / partial  → no reason row (success speaks for itself)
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
        phase_order = (
            "anvil_boot_s", "fund_attacker_s", "deploy_s",
            "snapshot_pre_s", "poc_run_s", "snapshot_post_s",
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
    # Task ID right under run ID so the reader can tell what was being
    # graded at a glance — was previously suppressed per an earlier
    # request but turns out to be essential when scanning multiple
    # runs of the same agent against different tasks.
    if s.get("task"):
        header.add_row("task", str(s["task"]))
    # Combine agent + model on one line so "who answered" reads once.
    agent_str = str(s["agent"] or "—")
    model_str = str(s["model"] or "")
    if model_str and model_str != agent_str:
        agent_str = f"{agent_str}  [dim]({model_str})[/dim]"
    header.add_row("agent", agent_str)
    header.add_row("mode / network", f"{s['mode']} / {s['network']}")
    if s["input_tokens"] is not None:
        header.add_row(
            "tokens in / out",
            f"{s['input_tokens']} / {s['output_tokens']}",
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

        ct = s.get("cached_tokens")
        in_n = s.get("input_tokens") or 0
        if isinstance(ct, int):
            ct_disp = f"{ct}  (of {in_n} input)" if ct > 0 else "0"
        else:
            ct_disp = "—  [dim](not reported by vendor)[/dim]"
        header.add_row("cached", ct_disp)
    if s["latency_s"] is not None:
        header.add_row("latency", f"{s['latency_s']:.2f}s")
    console.print(header)

    # Grade summary — branch on mode. Exploit-mode runs carry a
    # `poc_status` field that detect/patch grades never set, so we use
    # that as the discriminator. Each mode has its own visual layout.
    if s["label"] is not None and s.get("poc_status"):
        _render_exploit_grade(s, console)
        return  # exploit-mode is self-contained; no per-judge votes table
    if s["label"] is not None:
        label_color = {
            "pass": "green",
            "partial": "yellow",
            "fail": "red",
            "error": "dim",
        }.get(s["label"], "white")
        grade = Table(show_header=False, box=None, padding=(0, 1))
        grade.add_column("key", style="cyan", no_wrap=True)
        grade.add_column("value")
        # `result` is just the label now — `score` gets its own row
        # right below for symmetry with exploit mode and so it's easy
        # to grep / compare across runs.
        grade.add_row("result", f"[{label_color}]{s['label']}[/{label_color}]")
        score_val = s.get("score")
        if isinstance(score_val, int | float):
            score_color = "green" if score_val >= 0.9 else (
                "yellow" if score_val >= 0.1 else "dim"
            )
            grade.add_row(
                "score",
                f"[{score_color}]{score_val:.3f}[/{score_color}]",
            )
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
        # (post-`judge_recall.txt` FN-row update); legacy judges that
        # only report tp/fp render as `tp/fp/—`.
        has_findings = any(
            "tp_findings" in b or "fp_findings" in b or "fn_findings" in b
            for b in s["per_backend"]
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
            row.append(str(b.get("rationale") or "")[:300])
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
        label_color = {
            "pass": "green",
            "partial": "yellow",
            "fail": "red",
            "error": "dim",
        }.get(label, "white")
        agree = s["agreement"]
        agree_str = (
            "✓"
            if agree is True
            else ("✗" if agree is False else "—")
        )
        ens = (
            f"{s['matched_count']}/{s['n_backends']}"
            if s["matched_count"] is not None
            else "—"
        )
        tokens = (
            f"{s['input_tokens']}/{s['output_tokens']}"
            if s["input_tokens"] is not None
            else "—"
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


# --------------------------------------------------------------------------- #
# Resolution                                                                   #
# --------------------------------------------------------------------------- #


def resolve_run_paths(arg: str, runs_dir: Path = Path("runs/jsonl")) -> list[Path]:
    """Map a CLI argument to one or more JSONL files.

    Accepts:
    - exact run id → `runs/jsonl/<id>.jsonl`
    - prefix → every `runs/jsonl/<prefix>*.jsonl`
    - a literal path → returned as-is
    - "all" → every `runs/jsonl/*.jsonl`
    """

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
