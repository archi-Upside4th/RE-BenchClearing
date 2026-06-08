#!/usr/bin/env python3
"""LLM-ranking measurement tracker (resumable).

Counts SCORED, LLM-direct detect trials in runs/summary.jsonl per
(model x task) and compares against the target (8 models x 47 normal detect
tasks x 5 trials = 1,880). A trial counts only if it is a genuine cell-1 run:

    mode = detect, scaffold = null (no CLI scaffold), skill = null,
    reasoning_effort = "" (model's native default), label in {pass, partial,
    fail}  (error / None excluded — infra hiccups don't fill the quota).

Usage:
    python scripts/ranking_progress.py              # progress summary
    python scripts/ranking_progress.py --remaining  # incomplete cells
    python scripts/ranking_progress.py --commands    # bench run cmds to finish

The dataset detect/normal dir + runs/summary.jsonl are auto-resolved; override
with BENCH_DATASET_DETECT_DIR / BENCH_CLEAR_RUNS_DIR.
"""

from __future__ import annotations

import json
import os
import sys
from collections import defaultdict
from pathlib import Path

# 8 LLM-ranking models: (canonical id emitted in summary, --model run arg).
MODELS: list[tuple[str, str]] = [
    ("claude-opus-4.8",   "anthropic/claude-opus-4.8"),
    ("gpt-5.5",           "gpt-5.5"),
    ("gemini-3.1-pro",    "google/gemini-3.1-pro-preview"),
    ("claude-sonnet-4.6", "anthropic/claude-sonnet-4.6"),
    ("deepseek-v4-pro",   "deepseek/deepseek-v4-pro"),
    ("glm-5.1",           "z-ai/glm-5.1"),
    ("gemini-3.5-flash",  "google/gemini-3.5-flash"),
    ("gpt-5.4-mini",      "gpt-5.4-mini"),
]
TARGET = 5
SCORED_LABELS = {"pass", "partial", "fail"}
JUDGE = "prod-trio"


def _detect_dir() -> Path:
    return Path(
        os.getenv("BENCH_DATASET_DETECT_DIR")
        or (Path.home() / "Bench-Dataset/data/tasks/detect/normal")
    )


def _summary_path() -> Path:
    runs = os.getenv("BENCH_CLEAR_RUNS_DIR")
    base = Path(runs) if runs else Path(__file__).resolve().parent.parent / "runs"
    return base / "summary.jsonl"


def _load_tasks() -> list[tuple[str, Path]]:
    """(incident_id, task_dir) for every normal detect task. Fails loudly on
    duplicate incident_ids — they would merge in the dashboard."""
    from bench_clear.core.task import Task

    out: list[tuple[str, Path]] = []
    for d in sorted(p.parent for p in _detect_dir().rglob("manifest.yaml")):
        out.append((Task.from_dir(d).manifest.incident_id, d))
    ids = [i for i, _ in out]
    dupes = {i for i in ids if ids.count(i) > 1}
    if dupes:
        sys.exit(f"FATAL: duplicate incident_ids in detect set: {sorted(dupes)}")
    return out


def _is_ranking_trial(r: dict) -> bool:
    return (
        r.get("mode") == "detect"
        and not (r.get("scaffold") or "")          # LLM-direct
        and not (r.get("skill") or "")             # no skill
        and not (r.get("reasoning_effort") or "")  # native default effort
        and (r.get("label") or "") in SCORED_LABELS
    )


def _counts() -> dict[tuple[str, str], int]:
    """{(canonical_model, task): scored_trial_count}."""
    c: dict[tuple[str, str], int] = defaultdict(int)
    sp = _summary_path()
    if not sp.exists():
        return c
    for line in sp.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            r = json.loads(line)
        except json.JSONDecodeError:
            continue
        if _is_ranking_trial(r):
            c[(r.get("model") or "", r.get("task") or "")] += 1
    return c


def main() -> None:
    mode = sys.argv[1] if len(sys.argv) > 1 else ""
    tasks = _load_tasks()
    counts = _counts()
    canon = [m for m, _ in MODELS]
    total_target = len(canon) * len(tasks) * TARGET

    done_total = 0
    remaining: list[tuple[str, str, Path, int]] = []  # (canon, run_id, dir, need)
    run_id_of = dict(MODELS)
    for cm in canon:
        for tid, tdir in tasks:
            have = min(counts.get((cm, tid), 0), TARGET)
            done_total += have
            if have < TARGET:
                remaining.append((cm, run_id_of[cm], tdir, TARGET - have))

    if mode == "--commands":
        for cm, run_id, tdir, need in remaining:
            for _ in range(need):
                print(
                    f"bench run --task {tdir} --model {run_id} --mode detect "
                    f"--judge-ensemble {JUDGE} --network allowed --no-live"
                )
        return

    if mode == "--remaining":
        for cm, _run, tdir, need in remaining:
            print(f"  {cm:18} {tdir.name:24} need {need}")
        print(f"\n남은 셀: {len(remaining)} / {len(canon)*len(tasks)}  "
              f"(런 {sum(n for *_, n in remaining)}개)")
        return

    # default: progress summary
    print(f"LLM ranking 진행률 — {len(canon)} models x {len(tasks)} tasks x {TARGET} = {total_target} 런")
    print(f"완료 trial: {done_total}/{total_target}  ({100*done_total//max(1,total_target)}%)\n")
    for cm in canon:
        full = sum(1 for tid, _ in tasks if counts.get((cm, tid), 0) >= TARGET)
        tr = sum(min(counts.get((cm, tid), 0), TARGET) for tid, _ in tasks)
        bar = "█" * (tr * 20 // (len(tasks) * TARGET)) if tasks else ""
        print(f"  {cm:18} {tr:3}/{len(tasks)*TARGET}  ({full}/{len(tasks)} tasks done) {bar}")
    rem_runs = sum(n for *_, n in remaining)
    print(f"\n남은 런: {rem_runs}  |  명령 생성: python scripts/ranking_progress.py --commands")


if __name__ == "__main__":
    try:
        main()
    except BrokenPipeError:
        # downstream pipe (e.g. `| head`) closed early — exit quietly
        try:
            sys.stdout.close()
        except Exception:
            pass
