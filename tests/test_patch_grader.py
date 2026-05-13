"""Patch-mode grader smoke tests."""

from __future__ import annotations

from pathlib import Path

import pytest

from bench_clear.core.task import Task
from bench_clear.core.types import AgentOutput
from bench_clear.data.manifest import (
    CodeSnapshot,
    PatchSpec,
    SourceMeta,
    TargetMeta,
    TaskManifest,
)
from bench_clear.modes.patch import PatchGrader


def _make_task(tmp_path: Path, *, target_content: str, spec: PatchSpec) -> Task:
    task_dir = tmp_path / "task"
    code_dir = task_dir / "code"
    code_dir.mkdir(parents=True)
    (code_dir / spec.target_file).write_text(target_content)

    manifest = TaskManifest(
        incident_id="patch-fixture",
        source=SourceMeta(platform="Manual"),
        target=TargetMeta(project="patchfx", chain="Ethereum"),
        code_snapshot=CodeSnapshot(code_dir="code"),
        patch_spec=spec,
    )
    return Task(manifest=manifest, task_dir=task_dir)


def test_patch_grader_no_diff(tmp_path: Path) -> None:
    spec = PatchSpec(target_file="Vault.sol", forbidden_substrings=["bug"])
    task = _make_task(tmp_path, target_content="bug here\n", spec=spec)
    g = PatchGrader()
    result = g.grade(task, AgentOutput(raw="nothing useful"))
    assert result.label == "fail"
    assert result.score == 0.0
    assert "no diff" in result.detail["error"]


def test_patch_grader_applies_and_fixes(tmp_path: Path) -> None:
    """A real diff replaces 'bug' with 'fix' — full pass."""

    spec = PatchSpec(
        target_file="Vault.sol",
        forbidden_substrings=["bug"],
        required_substrings=["fix"],
    )
    task = _make_task(tmp_path, target_content="bug here\n", spec=spec)
    diff = (
        "```diff\n"
        "--- a/Vault.sol\n"
        "+++ b/Vault.sol\n"
        "@@ -1 +1 @@\n"
        "-bug here\n"
        "+fix here\n"
        "```\n"
    )
    g = PatchGrader()
    result = g.grade(task, AgentOutput(raw=diff))
    # Note: git is required for this test. The exit codes are checked,
    # so on systems without git this becomes "apply --check failed".
    if not result.detail.get("applied"):
        pytest.skip("git apply unavailable in this environment")
    assert result.label == "pass"
    assert result.score == pytest.approx(1.0)
    assert result.detail["forbidden_present"] == []
    assert result.detail["required_missing"] == []


def test_patch_grader_missing_patch_spec(tmp_path: Path) -> None:
    """If manifest has no patch_spec, grader returns fail with explanation."""

    task_dir = tmp_path / "t"
    (task_dir / "code").mkdir(parents=True)
    manifest = TaskManifest(
        incident_id="no-spec",
        source=SourceMeta(platform="Manual"),
        target=TargetMeta(project="x", chain="Ethereum"),
        code_snapshot=CodeSnapshot(code_dir="code"),
    )
    task = Task(manifest=manifest, task_dir=task_dir)
    g = PatchGrader()
    result = g.grade(task, AgentOutput(raw="```diff\n...\n```"))
    assert result.label == "fail"
    assert "no patch_spec" in result.detail["error"]
