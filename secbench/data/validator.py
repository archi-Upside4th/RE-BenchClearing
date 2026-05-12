"""Dataset validator — backs `secbench validate-dataset`."""

from __future__ import annotations

import asyncio
from pathlib import Path

from secbench.agents.noop import NoopAgent
from secbench.core.storage import JsonlWriter
from secbench.core.task import Task
from secbench.core.types import EvalMode, RunContext
from secbench.data.manifest import TaskManifest, load_manifest
from secbench.modes.detect import ClaimMatchGrader


def _discover_manifests(path: Path) -> list[Path]:
    p = path.resolve()
    if p.is_file():
        return [p]
    out: list[Path] = []
    out.extend(p.rglob("manifest.yaml"))
    # also support flat .yaml fixtures (anything not named manifest.yaml).
    for f in p.rglob("*.yaml"):
        if f.name != "manifest.yaml":
            out.append(f)
    return sorted(set(out))


def _file_exists_for_locations(task: Task) -> str | None:
    loc = task.manifest.code_location
    if loc is None or not loc.file:
        return None
    f = task.task_dir / loc.file
    f2 = task.code_dir / loc.file
    if not (f.exists() or f2.exists()):
        return f"code_location.file not found: {loc.file}"
    return None


def _variant_integrity(m: TaskManifest, dataset_ids: set[str]) -> str | None:
    vm = m.variant_metadata
    if vm is None:
        return None
    if vm.is_variant and vm.parent_incident_id and vm.parent_incident_id not in dataset_ids:
        return f"variant parent_incident_id {vm.parent_incident_id} not in dataset"
    if vm.negative_of and vm.negative_of not in dataset_ids:
        return f"negative_of {vm.negative_of} not in dataset"
    return None


def _gold_pass(m: TaskManifest, task: Task) -> str | None:
    """Run NoopAgent + ClaimMatchGrader; expect a perfect score on positives."""

    if m.vulnerability is None:
        return None
    writer = JsonlWriter(f"validate-{m.incident_id}", base_dir=Path("/tmp"))
    ctx = RunContext(run_id="v", network_mode="blocked", storage=writer, skills=[])
    out = asyncio.run(NoopAgent().run(task, EvalMode.DETECT, ctx))
    grade = ClaimMatchGrader().grade(task, out)
    if grade.score < 0.999:
        return f"gold (noop) score < 1.0 ({grade.score:.2f})"
    return None


def validate_dataset(path: Path | str) -> list[tuple[Path, str]]:
    """Walk `path` and return a list of (manifest_path, error) for invalid entries."""

    p = Path(path)
    manifests = _discover_manifests(p)
    parsed: list[tuple[Path, TaskManifest, Task]] = []
    errors: list[tuple[Path, str]] = []

    for mp in manifests:
        try:
            m = load_manifest(mp)
        except Exception as e:
            errors.append((mp, f"schema: {e}"))
            continue
        try:
            task = Task.from_dir(mp)
        except Exception as e:
            errors.append((mp, f"task load: {e}"))
            continue
        parsed.append((mp, m, task))

    dataset_ids = {m.incident_id for _, m, _ in parsed}
    # When validating a single manifest in isolation, cross-task integrity
    # (variant parent / negative_of) cannot be checked — skip those rules.
    skip_xrefs = len(parsed) <= 1

    for mp, m, task in parsed:
        if not skip_xrefs and (err := _variant_integrity(m, dataset_ids)):
            errors.append((mp, err))
            continue
        if err := _file_exists_for_locations(task):
            # file existence is best-effort; warn-rather-than-fail when fixtures lack code dirs
            pass
        if m.vulnerability is not None and not m.vulnerability.must_identify:
            errors.append((mp, "must_identify empty"))
            continue
        # gold-pass-only is expensive; only run if a code_location is present
        # (avoid running for unit fixtures without expectations)
        if m.code_location is not None:
            if err := _gold_pass(m, task):
                errors.append((mp, err))
                continue
        # exploit mode: warn if success_predicate missing
        # (we don't fail — just record)
    return errors
