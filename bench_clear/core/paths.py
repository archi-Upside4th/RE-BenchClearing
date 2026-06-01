"""Run-output path resolution.

All run artifacts live under a single root, `BENCH_CLEAR_RUNS_DIR`
(default `runs`). These helpers read the env at CALL time (not import
time) so tests can redirect output via monkeypatch and `--run`-time env
overrides take effect.
"""

from __future__ import annotations

import os
from pathlib import Path


def runs_root() -> Path:
    """Root dir for all run output. `BENCH_CLEAR_RUNS_DIR` or `runs`."""
    return Path(os.getenv("BENCH_CLEAR_RUNS_DIR", "runs"))


def jsonl_dir() -> Path:
    return runs_root() / "jsonl"


def reports_dir() -> Path:
    return runs_root() / "reports"


def pocs_dir() -> Path:
    return runs_root() / "pocs"


def thinking_dir() -> Path:
    return runs_root() / "thinking_process"


def judge_cache_dir() -> Path:
    """Judge-cache dir. Explicit `BENCH_CLEAR_JUDGE_CACHE_DIR` wins;
    otherwise `<runs_root>/judge_cache`."""
    env = os.getenv("BENCH_CLEAR_JUDGE_CACHE_DIR")
    return Path(env) if env else runs_root() / "judge_cache"


def summary_csv() -> Path:
    return runs_root() / "summary.csv"


def summary_jsonl() -> Path:
    return runs_root() / "summary.jsonl"


def jsonl_glob() -> str:
    """Glob string for every run JSONL (analysis entry points)."""
    return str(jsonl_dir() / "*.jsonl")


__all__ = [
    "jsonl_dir",
    "jsonl_glob",
    "judge_cache_dir",
    "pocs_dir",
    "reports_dir",
    "runs_root",
    "summary_csv",
    "summary_jsonl",
    "thinking_dir",
]
