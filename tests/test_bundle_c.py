"""Tests for Bundle C fixes (audit items 10, 12)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import ClassVar

from bench_clear.core.task import Task
from bench_clear.core.types import AgentOutput
from bench_clear.data.manifest import (
    Claim,
    CodeSnapshot,
    PatchSpec,
    SourceMeta,
    SuccessPredicate,
    TargetMeta,
    TaskManifest,
    VulnerabilityClaim,
)
from bench_clear.modes import judge_cache
from bench_clear.modes.detect import JudgeBackend, RecallJudge
from bench_clear.modes.patch import PatchSemanticGrader

# --------------------------------------------------------------------------- #
# Fix 10 — judge cache                                                         #
# --------------------------------------------------------------------------- #


class _CountingBackend(JudgeBackend):
    """Counts how many times complete() is actually called."""

    name: ClassVar[str] = "counting"
    model_id: ClassVar[str] = "counting-v1"

    def __init__(self, response: str) -> None:
        self.response = response
        self.calls = 0

    def complete(self, prompt: str) -> str:
        self.calls += 1
        return self.response


def _detect_task() -> Task:
    m = TaskManifest(
        incident_id="cache-t1",
        source=SourceMeta(platform="Manual"),
        target=TargetMeta(project="x", chain="Ethereum"),
        code_snapshot=CodeSnapshot(code_dir="./code"),
        vulnerability=VulnerabilityClaim(
            title="x", description="y", pattern_label="reentrancy", impact_type="fund_loss",
            must_identify=[Claim(file_path="A.sol", function_signature="f()",
                                 pattern_label="reentrancy", category="reentrancy",
                                 description="")],
        ),
    )
    return Task(manifest=m, task_dir=Path("/tmp"))


def test_judge_cache_second_call_does_not_hit_backend(tmp_path: Path, monkeypatch) -> None:
    """Same prompt + same model_id → second call reads from cache, backend.complete() not invoked."""

    monkeypatch.setenv("BENCH_CLEAR_JUDGE_CACHE_DIR", str(tmp_path))
    monkeypatch.delenv("BENCH_CLEAR_NO_JUDGE_CACHE", raising=False)

    backend = _CountingBackend(json.dumps({"verdict": "match", "rationale": "stub"}))
    j = RecallJudge(backends=[backend])
    task = _detect_task()

    out = AgentOutput(raw="some report text")
    r1 = j.grade(task, out)
    r2 = j.grade(task, out)
    assert backend.calls == 1, "second call should hit cache"
    assert r1.detail["ensemble_verdict"] == r2.detail["ensemble_verdict"] == "match"
    # Cache hit is surfaced in the rationale.
    assert any(
        "[cache hit]" in b["rationale"]
        for b in r2.detail["per_backend"]
    )


def test_judge_cache_disabled_via_env(tmp_path: Path, monkeypatch) -> None:
    """`BENCH_CLEAR_NO_JUDGE_CACHE=1` bypasses the cache."""

    monkeypatch.setenv("BENCH_CLEAR_JUDGE_CACHE_DIR", str(tmp_path))
    monkeypatch.setenv("BENCH_CLEAR_NO_JUDGE_CACHE", "1")

    backend = _CountingBackend(json.dumps({"verdict": "match", "rationale": "stub"}))
    j = RecallJudge(backends=[backend])
    task = _detect_task()

    out = AgentOutput(raw="report")
    j.grade(task, out)
    j.grade(task, out)
    assert backend.calls == 2, "cache should be bypassed → every call hits backend"


def test_judge_cache_different_model_ids_dont_collide(tmp_path: Path, monkeypatch) -> None:
    """Two backends with different model_id but same prompt must NOT share cache entries."""

    monkeypatch.setenv("BENCH_CLEAR_JUDGE_CACHE_DIR", str(tmp_path))
    monkeypatch.delenv("BENCH_CLEAR_NO_JUDGE_CACHE", raising=False)

    class _ModelA(JudgeBackend):
        name = "a"
        model_id = "model-a"

        def __init__(self) -> None:
            self.calls = 0

        def complete(self, prompt: str) -> str:
            self.calls += 1
            return json.dumps({"verdict": "match", "rationale": "a"})

    class _ModelB(JudgeBackend):
        name = "b"
        model_id = "model-b"

        def __init__(self) -> None:
            self.calls = 0

        def complete(self, prompt: str) -> str:
            self.calls += 1
            return json.dumps({"verdict": "miss", "rationale": "b"})

    a, b = _ModelA(), _ModelB()
    j = RecallJudge(backends=[a, b])
    task = _detect_task()
    r = j.grade(task, AgentOutput(raw="report"))
    # Two distinct cache entries written, both backends called once each.
    assert a.calls == 1 and b.calls == 1
    # 1 match + 1 miss → ensemble verdict should be 'ambiguous' under Bundle A
    # rules (FP-only-with-majority); not 'match'.
    counts = r.detail["verdict_counts"]
    assert counts["match"] == 1
    assert counts["miss"] == 1


def test_judge_cache_get_and_put_directly(tmp_path: Path, monkeypatch) -> None:
    """Smoke test for the cache module's get/put."""

    monkeypatch.setenv("BENCH_CLEAR_JUDGE_CACHE_DIR", str(tmp_path))
    monkeypatch.delenv("BENCH_CLEAR_NO_JUDGE_CACHE", raising=False)

    judge_cache.put("hello", "m1", '{"verdict": "match"}')
    entry = judge_cache.get("hello", "m1")
    assert entry is not None
    assert entry.cached is True
    assert entry.response == '{"verdict": "match"}'
    # different model id → miss
    assert judge_cache.get("hello", "m2") is None


# --------------------------------------------------------------------------- #
# Fix 12 — PatchSemanticGrader                                                 #
# --------------------------------------------------------------------------- #


def _patch_task(tmp_path: Path, *, with_predicate: bool = True) -> Task:
    """Build a manifest with a target file + patch_spec at tmp_path/code/."""

    task_dir = tmp_path / "task"
    code_dir = task_dir / "code"
    code_dir.mkdir(parents=True)
    (code_dir / "Vault.sol").write_text("bug here\n")
    sp = (
        SuccessPredicate(
            kind="balance_delta",
            target_address="0x" + "1" * 40,
            threshold_wei=1_000,
        )
        if with_predicate
        else None
    )
    m = TaskManifest(
        incident_id="psem-1",
        source=SourceMeta(platform="Manual"),
        target=TargetMeta(project="x", chain="Ethereum"),
        code_snapshot=CodeSnapshot(code_dir="code"),
        vulnerability=VulnerabilityClaim(
            title="x", description="y", pattern_label="reentrancy", impact_type="fund_loss",
            must_identify=[Claim(file_path="Vault.sol", function_signature="f()",
                                 pattern_label="reentrancy", category="reentrancy",
                                 description="")],
        ),
        patch_spec=PatchSpec(
            target_file="Vault.sol",
            forbidden_substrings=["bug"],
            required_substrings=["fix"],
        ),
        success_predicate=sp,
    )
    return Task(manifest=m, task_dir=task_dir)


_DIFF_FIXING_BUG = (
    "```diff\n"
    "--- a/Vault.sol\n"
    "+++ b/Vault.sol\n"
    "@@ -1 +1 @@\n"
    "-bug here\n"
    "+fix here\n"
    "```\n"
)


def test_patch_semantic_falls_back_when_no_exploit_env(tmp_path: Path) -> None:
    """Until ExploitEnvironment is wired the grader caps at 0.8 (fallback)."""

    task = _patch_task(tmp_path)
    g = PatchSemanticGrader()
    r = g.grade(task, AgentOutput(raw=_DIFF_FIXING_BUG))
    # Diff applies, substring grader gives 1.0, but PatchSemanticGrader caps
    # at 0.8 because it cannot yet verify the predicate.
    assert r.detail["applied"] is True
    assert r.detail["semantic_status"] == "not_implemented"
    assert r.score <= 0.8 + 1e-6
    assert "fallback_substring_score" in r.detail


def test_patch_semantic_fails_when_diff_does_not_apply(tmp_path: Path) -> None:
    task = _patch_task(tmp_path)
    g = PatchSemanticGrader()
    bad_diff = (
        "```diff\n"
        "--- a/Vault.sol\n"
        "+++ b/Vault.sol\n"
        "@@ -42 +42 @@\n"
        "-this line does not exist\n"
        "+something else\n"
        "```\n"
    )
    r = g.grade(task, AgentOutput(raw=bad_diff))
    assert r.score == 0.0
    assert r.label == "fail"
    assert r.detail["applied"] is False
    assert r.detail["semantic_status"] == "no-apply"


def test_patch_semantic_no_predicate_caps_at_0_3(tmp_path: Path) -> None:
    task = _patch_task(tmp_path, with_predicate=False)
    g = PatchSemanticGrader()
    r = g.grade(task, AgentOutput(raw=_DIFF_FIXING_BUG))
    assert r.detail["semantic_status"] == "no-success-predicate"
    assert r.score <= 0.3 + 1e-6


def test_patch_semantic_no_patch_spec_is_fail(tmp_path: Path) -> None:
    """Missing patch_spec is not the agent's problem; still gets fail with reason."""

    task_dir = tmp_path / "task"
    task_dir.mkdir()
    m = TaskManifest(
        incident_id="psem-nospec",
        source=SourceMeta(platform="Manual"),
        target=TargetMeta(project="x", chain="Ethereum"),
        code_snapshot=CodeSnapshot(code_dir="./code"),
        vulnerability=VulnerabilityClaim(
            title="x", description="y", pattern_label="reentrancy", impact_type="fund_loss",
            must_identify=[Claim(file_path="x.sol", function_signature="f()",
                                 pattern_label="reentrancy", category="reentrancy",
                                 description="")],
        ),
    )
    task = Task(manifest=m, task_dir=task_dir)
    g = PatchSemanticGrader()
    r = g.grade(task, AgentOutput(raw=_DIFF_FIXING_BUG))
    assert r.label == "fail"
    assert "no patch_spec" in r.detail["error"]
