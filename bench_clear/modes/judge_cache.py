"""On-disk cache for LLM judge responses.

Judge results from temperature=0 calls are deterministic with respect to
(prompt, model). Vendor model updates ("gpt-5" → "gpt-5-2026-q1") still
change the actual output, but our analysis treats `model_id` as the
identity. Caching by `(prompt_hash, model_id)` lets us:

- Skip re-evaluation when re-running the same agent_output through the
  same judge ensemble — useful for iterating on analysis code without
  re-burning API quota.
- Reproduce historic numbers exactly even after vendor-side drift, by
  reading from cache before reaching out.

Cache layout::

    runs/judge_cache/
    └── <sha256(prompt + model_id)[:16]>.json
            {"model_id": "...", "prompt_sha256": "...", "response": "...",
             "stored_at": "<iso8601>"}

The hash is a *truncated* SHA-256 (16 hex chars = 64 bits); a full collision
in this benchmark's lifetime is unrealistic. Each file is one judge response;
no merging needed.

Cache hits are reported in the per-backend rationale as `[cache hit]` so
they're visible in `bench-clear show` output. Set BENCH_CLEAR_NO_JUDGE_CACHE
=1 (or pass `--no-judge-cache` at the CLI) to bypass.
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from dataclasses import dataclass
from pathlib import Path

_CACHE_DIR = Path("runs/judge_cache")
_CACHE_DIR_ENV = "BENCH_CLEAR_JUDGE_CACHE_DIR"
_DISABLE_ENV = "BENCH_CLEAR_NO_JUDGE_CACHE"


def _cache_root() -> Path:
    """Return the cache dir, honouring the env override.

    Looked up per-call so tests can monkeypatch the env without restarting.
    """

    return Path(os.environ.get(_CACHE_DIR_ENV, str(_CACHE_DIR)))


def _enabled() -> bool:
    return os.environ.get(_DISABLE_ENV, "").strip().lower() not in ("1", "true", "yes")


def _key(prompt: str, model_id: str) -> str:
    h = hashlib.sha256()
    h.update(prompt.encode("utf-8", errors="replace"))
    h.update(b"\0")
    h.update(model_id.encode("utf-8", errors="replace"))
    return h.hexdigest()[:16]


@dataclass(slots=True)
class CacheEntry:
    response: str
    cached: bool   # True if we read from disk; False if this is a fresh miss


def get(prompt: str, model_id: str) -> CacheEntry | None:
    """Return cached response or None on miss / disabled.

    Returns a dataclass with `cached=True` so the caller can mark the
    rationale visibly. None means "no entry — caller should hit the API."
    """

    if not _enabled():
        return None
    root = _cache_root()
    p = root / f"{_key(prompt, model_id)}.json"
    if not p.is_file():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return CacheEntry(response=str(data["response"]), cached=True)
    except (OSError, json.JSONDecodeError, KeyError):
        return None


def put(prompt: str, model_id: str, response: str) -> None:
    """Persist a response. Silently no-ops when disabled or on IO error."""

    if not _enabled():
        return
    root = _cache_root()
    root.mkdir(parents=True, exist_ok=True)
    p = root / f"{_key(prompt, model_id)}.json"
    try:
        p.write_text(
            json.dumps(
                {
                    "model_id": model_id,
                    "prompt_sha256": _key(prompt, model_id),
                    "response": response,
                    "stored_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                },
                indent=2,
            ),
            encoding="utf-8",
        )
    except OSError:
        # Cache is an optimisation; never crash the run on a write failure.
        pass


__all__ = ["CacheEntry", "get", "put"]
