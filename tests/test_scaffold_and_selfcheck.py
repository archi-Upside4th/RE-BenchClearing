"""CTF authoring tooling tests — `bench-clear new-task` + `bench-clear self-check`."""

from __future__ import annotations

from pathlib import Path

import pytest

from bench_clear.core.types import EvalMode
from bench_clear.data.manifest import load_manifest
from bench_clear.data.scaffold import scaffold_task
from bench_clear.data.self_check import self_check


def test_scaffold_creates_expected_files(tmp_path: Path) -> None:
    written = scaffold_task(tmp_path, task_id="ctf-x", modes=["detect", "exploit"])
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

    scaffold_task(tmp_path, task_id="ctf-parse", modes=["detect", "exploit"])
    m = load_manifest(tmp_path / "ctf-parse" / "manifest.yaml")
    assert m.incident_id == "ctf-parse"
    assert m.task_type == "synthetic_ctf"
    assert m.target.solc_version == "0.8.24"
    assert m.target.compiler_settings is not None
    assert m.target.compiler_settings.optimizer is True
    assert m.success_predicate is not None
    assert m.deployment is not None
    assert m.deployment.script_path == "./exploit/Deploy.s.sol"


def test_scaffold_detect_only(tmp_path: Path) -> None:
    scaffold_task(tmp_path, task_id="ctf-d", modes=["detect"])
    m = load_manifest(tmp_path / "ctf-d" / "manifest.yaml")
    assert m.success_predicate is None
    assert m.deployment is None
    # exploit/ directory NOT created for detect-only
    assert not (tmp_path / "ctf-d" / "exploit").exists()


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
    code-dir-exists (no .sol yet)."""

    scaffold_task(tmp_path, task_id="ctf-fresh", modes=["detect", "exploit"])
    report = self_check(tmp_path / "ctf-fresh")
    by_name = {r.name: r for r in report.results}
    assert by_name["schema"].status == "pass"
    assert by_name["code-dir-exists"].status == "fail"
    assert report.ok is False


def test_self_check_mode_filter(tmp_path: Path) -> None:
    """If the caller restricts modes, exploit checks are skipped."""

    scaffold_task(tmp_path, task_id="ctf-modefilter", modes=["detect", "exploit"])
    report = self_check(tmp_path / "ctf-modefilter", modes=[EvalMode.DETECT])
    names = {r.name for r in report.results}
    assert "deployment-spec" not in names
