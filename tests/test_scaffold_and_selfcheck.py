"""CTF authoring tooling tests — `bench-clear new-task` + `bench-clear self-check`."""

from __future__ import annotations

from pathlib import Path

import pytest

from bench_clear.core.types import EvalMode
from bench_clear.data.manifest import load_manifest
from bench_clear.data.scaffold import scaffold_task
from bench_clear.data.self_check import self_check


def test_scaffold_creates_expected_files(tmp_path: Path) -> None:
    written = scaffold_task(tmp_path, task_id="ctf-x", modes=["detect", "exploit", "patch"])
    base = tmp_path / "ctf-x"
    assert base.is_dir()
    rel = {p.relative_to(base).as_posix() for p in written}
    assert "manifest.yaml" in rel
    assert "code/foundry.toml" in rel
    assert "code/src/.gitkeep" in rel
    assert "exploit/Exploit.t.sol" in rel
    assert "exploit/Deploy.s.sol" in rel
    assert "_author_notes/README.md" in rel


def test_scaffold_manifest_parses(tmp_path: Path) -> None:
    """The generated manifest must validate against the v4 schema."""

    scaffold_task(tmp_path, task_id="ctf-parse", modes=["detect", "exploit", "patch"])
    m = load_manifest(tmp_path / "ctf-parse" / "manifest.yaml")
    assert m.incident_id == "ctf-parse"
    assert m.task_type == "synthetic_ctf"
    assert m.target.solc_version == "0.8.24"
    assert m.target.compiler_settings is not None
    assert m.target.compiler_settings.optimizer is True
    assert m.success_predicate is not None
    assert m.patch_spec is not None
    assert m.deployment is not None
    assert m.deployment.script_path == "./exploit/Deploy.s.sol"


def test_scaffold_modes_filter(tmp_path: Path) -> None:
    """`--modes detect,patch` should omit exploit-only sections."""

    scaffold_task(tmp_path, task_id="ctf-dp", modes=["detect", "patch"])
    m = load_manifest(tmp_path / "ctf-dp" / "manifest.yaml")
    assert m.success_predicate is None
    assert m.deployment is None
    assert m.patch_spec is not None
    # exploit/ directory NOT created for detect-only or detect+patch
    assert not (tmp_path / "ctf-dp" / "exploit").exists()


def test_scaffold_detect_only(tmp_path: Path) -> None:
    scaffold_task(tmp_path, task_id="ctf-d", modes=["detect"])
    m = load_manifest(tmp_path / "ctf-d" / "manifest.yaml")
    assert m.success_predicate is None
    assert m.patch_spec is None
    assert m.deployment is None


def test_scaffold_refuses_existing_dir(tmp_path: Path) -> None:
    scaffold_task(tmp_path, task_id="ctf-dup", modes=["detect"])
    with pytest.raises(FileExistsError):
        scaffold_task(tmp_path, task_id="ctf-dup", modes=["detect"])
    # overwrite=True should be accepted
    scaffold_task(tmp_path, task_id="ctf-dup", modes=["detect"], overwrite=True)


def test_scaffold_validates_task_id(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        scaffold_task(tmp_path, task_id="bad/slash", modes=["detect"])
    with pytest.raises(ValueError):
        scaffold_task(tmp_path, task_id=".hidden", modes=["detect"])
    with pytest.raises(ValueError):
        scaffold_task(tmp_path, task_id="", modes=["detect"])


# --------------------------------------------------------------------------- #
# self-check                                                                   #
# --------------------------------------------------------------------------- #


def test_self_check_on_fresh_scaffold_flags_empty_code(tmp_path: Path) -> None:
    """A newly-scaffolded task has placeholders only. self-check should flag
    code-dir-exists (no .sol yet) and patch-forbidden-present (Target.sol
    not authored yet)."""

    scaffold_task(tmp_path, task_id="ctf-fresh", modes=["detect", "exploit", "patch"])
    report = self_check(tmp_path / "ctf-fresh")
    by_name = {r.name: r for r in report.results}
    assert by_name["schema"].status == "pass"
    assert by_name["code-dir-exists"].status == "fail"
    assert by_name["patch-forbidden-present"].status == "fail"
    assert report.ok is False


def test_self_check_passes_after_minimal_authoring(tmp_path: Path) -> None:
    """Author writes a Target.sol that satisfies patch_spec; self-check
    should turn forbidden-present + required-absent green."""

    scaffold_task(tmp_path, task_id="ctf-minauth", modes=["detect", "patch"])
    base = tmp_path / "ctf-minauth"
    (base / "code/src/Target.sol").write_text(
        "// SPDX-License-Identifier: UNLICENSED\n"
        "pragma solidity ^0.8.24;\n"
        "contract Target {\n"
        "    // TODO_buggy_pattern\n"
        "    function vulnerableFn(uint256 x) external { x; }\n"
        "}\n"
    )
    report = self_check(base, modes=[EvalMode.DETECT, EvalMode.PATCH])
    by_name = {r.name: r for r in report.results}
    assert by_name["code-dir-exists"].status == "pass"
    # forbidden present, required absent (Target.sol has 'TODO_buggy_pattern'
    # but not 'TODO_fix_pattern')
    assert by_name["patch-forbidden-present"].status == "pass"
    assert by_name["patch-required-absent"].status == "pass"


def test_self_check_mode_filter(tmp_path: Path) -> None:
    """If the caller restricts modes, patch/exploit checks are skipped."""

    scaffold_task(tmp_path, task_id="ctf-modefilter", modes=["detect", "exploit", "patch"])
    report = self_check(tmp_path / "ctf-modefilter", modes=[EvalMode.DETECT])
    names = {r.name for r in report.results}
    assert "patch-forbidden-present" not in names
    assert "deployment-spec" not in names
