"""Shared pytest fixtures."""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _disable_judge_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    """Hard-disable the judge cache for every test.

    The cache is process-global (lives on disk) and would otherwise let one
    test's stub response leak into a later test's verdict tally — stub
    backends often share names / model_id, so they collide on the
    `sha256(prompt + model_id)` cache key.

    Tests that want to exercise the cache itself (test_bundle_c.py) override
    this fixture per-test by setting `BENCH_CLEAR_JUDGE_CACHE_DIR` to a tmp
    path and `delenv("BENCH_CLEAR_NO_JUDGE_CACHE")`.
    """

    monkeypatch.setenv("BENCH_CLEAR_NO_JUDGE_CACHE", "1")
