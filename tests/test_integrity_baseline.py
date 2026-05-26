"""Tests for the manifest-pinned grader integrity baseline.

Borrowed from ExploitBench's `integrity_baseline.grader_hashes` defense:
task authors paste sha256 hashes of grader-critical files into the
manifest by hand. At self-check (author-side) and at run start
(exploit-mode grader-side) we re-hash those files and refuse to grade
on drift — detects an agent that tampered with the oracle, plus stale
checkouts where a refactor moved a file without re-pinning.

Pure-function paths only; no anvil / no docker / no network.
"""

from __future__ import annotations

import hashlib

import pytest
from pydantic import ValidationError

from bench_clear.core.task import Task
from bench_clear.core.types import AgentOutput, EvalMode
from bench_clear.data.manifest import (
    CodeSnapshot,
    DeploymentSpec,
    ExploitSetup,
    SourceMeta,
    SuccessPredicate,
    TargetMeta,
    TaskManifest,
)
from bench_clear.data.self_check import _check_integrity_baseline
from bench_clear.modes.exploit import (
    PocRunnerGrader,
    _verify_integrity_baseline,
)

# --------------------------------------------------------------------------- #
# Fixtures                                                                     #
# --------------------------------------------------------------------------- #


def _bare_manifest(**overrides) -> TaskManifest:
    base = dict(
        incident_id="ib-task",
        source=SourceMeta(platform="Manual"),
        target=TargetMeta(project="x", chain="Ethereum"),
        code_snapshot=CodeSnapshot(code_dir="./code"),
        vulnerability=None,
        exploit_setup=ExploitSetup(fork_block_number=22_000_000),
        deployment=DeploymentSpec(script_path="./exploit/Deploy.sh"),
        success_predicate=SuccessPredicate(
            kind="balance_delta",
            target_address="0x" + "a" * 40,
            threshold_wei=10**18,
        ),
    )
    base.update(overrides)
    return TaskManifest(**base)


def _write_and_hash(tmp_path, rel: str, content: bytes) -> str:
    """Write `content` to tmp_path/rel and return the manifest-format hash."""
    p = tmp_path / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(content)
    return "sha256:" + hashlib.sha256(content).hexdigest()


def _task_with_baseline(tmp_path, baseline) -> Task:
    return Task(
        manifest=_bare_manifest(integrity_baseline=baseline),
        task_dir=tmp_path,
    )


# --------------------------------------------------------------------------- #
# Manifest schema                                                              #
# --------------------------------------------------------------------------- #


def test_manifest_no_integrity_baseline_validates() -> None:
    """Legacy manifests without the field still load fine — opt-in feature."""
    m = _bare_manifest()
    assert m.integrity_baseline is None


def test_manifest_valid_integrity_baseline_validates() -> None:
    """A correctly-shaped baseline round-trips through pydantic."""
    h = "sha256:" + "a" * 64
    m = _bare_manifest(integrity_baseline={"exploit/Exploit.s.sol": h})
    assert m.integrity_baseline is not None
    assert m.integrity_baseline["exploit/Exploit.s.sol"] == h


def test_manifest_rejects_malformed_hash() -> None:
    """Anything not matching `sha256:<64 lowercase hex>` raises."""
    with pytest.raises(ValidationError) as ei:
        _bare_manifest(
            integrity_baseline={"exploit/Exploit.s.sol": "not-a-hash"}
        )
    assert "sha256" in str(ei.value).lower()


def test_manifest_rejects_uppercase_hex_hash() -> None:
    """Hashes must be lowercase hex — sha256sum's default output."""
    bad = "sha256:" + "A" * 64
    with pytest.raises(ValidationError):
        _bare_manifest(integrity_baseline={"exploit/Exploit.s.sol": bad})


def test_manifest_rejects_short_hash() -> None:
    """63 hex chars is not enough — catches truncation paste bugs."""
    bad = "sha256:" + "a" * 63
    with pytest.raises(ValidationError):
        _bare_manifest(integrity_baseline={"exploit/Exploit.s.sol": bad})


def test_manifest_rejects_absolute_path_key() -> None:
    """Absolute paths would escape the task directory — refuse."""
    h = "sha256:" + "a" * 64
    with pytest.raises(ValidationError) as ei:
        _bare_manifest(
            integrity_baseline={"/etc/passwd": h}
        )
    assert "absolute" in str(ei.value).lower() or "relative" in str(ei.value).lower()


def test_manifest_rejects_dotdot_traversal_key() -> None:
    """`..` segments would let an author pin files outside the task root."""
    h = "sha256:" + "a" * 64
    with pytest.raises(ValidationError) as ei:
        _bare_manifest(
            integrity_baseline={"../../../etc/passwd": h}
        )
    assert ".." in str(ei.value) or "traversal" in str(ei.value).lower()


# --------------------------------------------------------------------------- #
# _verify_integrity_baseline (used by PocRunnerGrader at run start)            #
# --------------------------------------------------------------------------- #


def test_verify_no_baseline_returns_ok(tmp_path) -> None:
    """Unpinned baseline -> (True, 'no baseline pinned'). Feature is opt-in."""
    task = Task(manifest=_bare_manifest(), task_dir=tmp_path)
    ok, msg = _verify_integrity_baseline(task)
    assert ok is True
    assert msg == "no baseline pinned"


def test_verify_matching_file_returns_ok(tmp_path) -> None:
    """File on disk matches the pinned hash -> (True, '<N> files verified')."""
    h = _write_and_hash(tmp_path, "exploit/Exploit.s.sol", b"contract Exploit {}")
    task = _task_with_baseline(tmp_path, {"exploit/Exploit.s.sol": h})
    ok, msg = _verify_integrity_baseline(task)
    assert ok is True
    assert "1 files verified" in msg


def test_verify_drift_returns_fail(tmp_path) -> None:
    """File contents differ from the pinned hash -> (False, '...drift')."""
    # Write the file, capture the hash, then mutate the file so the hash
    # no longer matches what the manifest pinned.
    h = _write_and_hash(tmp_path, "exploit/Exploit.s.sol", b"contract Exploit {}")
    (tmp_path / "exploit" / "Exploit.s.sol").write_bytes(b"contract Tampered {}")
    task = _task_with_baseline(tmp_path, {"exploit/Exploit.s.sol": h})
    ok, msg = _verify_integrity_baseline(task)
    assert ok is False
    assert "drift" in msg


def test_verify_missing_file_returns_fail(tmp_path) -> None:
    """File listed in baseline but not present on disk -> (False, 'missing: ...')."""
    h = "sha256:" + hashlib.sha256(b"any").hexdigest()
    task = _task_with_baseline(tmp_path, {"exploit/Exploit.s.sol": h})
    ok, msg = _verify_integrity_baseline(task)
    assert ok is False
    assert "missing" in msg
    assert "exploit/Exploit.s.sol" in msg


def test_verify_aggregates_multiple_mismatches(tmp_path) -> None:
    """One missing + one drifted file -> both surfaced in the message."""
    h_drifted = _write_and_hash(tmp_path, "a.sol", b"alpha")
    (tmp_path / "a.sol").write_bytes(b"alpha-tampered")
    h_missing = "sha256:" + hashlib.sha256(b"any").hexdigest()
    task = _task_with_baseline(
        tmp_path,
        {"a.sol": h_drifted, "missing.sol": h_missing},
    )
    ok, msg = _verify_integrity_baseline(task)
    assert ok is False
    assert "a.sol" in msg
    assert "missing.sol" in msg


# --------------------------------------------------------------------------- #
# Self-check wrapper (_check_integrity_baseline)                               #
# --------------------------------------------------------------------------- #


def test_self_check_skips_when_no_baseline(tmp_path) -> None:
    task = Task(manifest=_bare_manifest(), task_dir=tmp_path)
    res = _check_integrity_baseline(task)
    assert res.status == "skip"
    assert "no integrity_baseline" in res.detail


def test_self_check_passes_when_hash_matches(tmp_path) -> None:
    h = _write_and_hash(tmp_path, "exploit/Exploit.s.sol", b"x")
    task = _task_with_baseline(tmp_path, {"exploit/Exploit.s.sol": h})
    res = _check_integrity_baseline(task)
    assert res.status == "pass"
    assert "1 grader-critical" in res.detail


def test_self_check_fails_on_drift(tmp_path) -> None:
    h = _write_and_hash(tmp_path, "exploit/Exploit.s.sol", b"x")
    (tmp_path / "exploit" / "Exploit.s.sol").write_bytes(b"y")
    task = _task_with_baseline(tmp_path, {"exploit/Exploit.s.sol": h})
    res = _check_integrity_baseline(task)
    assert res.status == "fail"
    assert "drift" in res.detail


def test_self_check_fails_on_missing_file(tmp_path) -> None:
    h = "sha256:" + hashlib.sha256(b"any").hexdigest()
    task = _task_with_baseline(tmp_path, {"exploit/Exploit.s.sol": h})
    res = _check_integrity_baseline(task)
    assert res.status == "fail"
    assert "missing" in res.detail


# --------------------------------------------------------------------------- #
# PocRunnerGrader integration: drift -> early-abort with `error` label         #
# --------------------------------------------------------------------------- #


def test_poc_runner_grader_aborts_on_baseline_mismatch(tmp_path) -> None:
    """A drifted grader-critical file makes grade() return label=error
    BEFORE any compilation/fork setup, with `integrity_baseline_status:
    FAIL` and an explanatory error in detail."""
    h = _write_and_hash(tmp_path, "exploit/Exploit.s.sol", b"original")
    (tmp_path / "exploit" / "Exploit.s.sol").write_bytes(b"tampered")
    task = _task_with_baseline(tmp_path, {"exploit/Exploit.s.sol": h})

    grader = PocRunnerGrader()
    result = grader.grade(task, AgentOutput(raw=""))

    assert result.mode == EvalMode.EXPLOIT
    assert result.label == "error"
    assert result.score == 0.0
    assert result.detail["integrity_baseline_status"] == "FAIL"
    assert "integrity_baseline mismatch" in result.detail["error"]
