"""Dataset validator — backs `bench-clear validate-dataset`."""

from __future__ import annotations

import asyncio
from pathlib import Path

from bench_clear.agents.noop import NoopAgent
from bench_clear.core.storage import JsonlWriter
from bench_clear.core.task import Task
from bench_clear.core.types import EvalMode, RunContext
from bench_clear.data.manifest import TaskManifest, load_manifest
from bench_clear.modes.detect import ClaimMatchGrader


def _discover_manifests(path: Path) -> list[Path]:
    """Find manifest files under `path`, skipping known test/broken fixtures.

    Skipped:
    - any path whose parent is named `_fixtures` (those exist specifically
      to fail validation in unit tests — they shouldn't poison real runs)
    - any path component starting with `__` (test scaffolding)
    - any path under a vendored / build / author-side helper directory
      (`lib/`, `node_modules/`, `out/`, `cache/`, `broadcast/`,
      `workspaces/`). These contain unrelated YAMLs — pnpm-lockfiles,
      author-side stripped manifests, forge build artefacts — that the
      old loose `rglob("*.yaml")` glob picked up and tried to validate
      as task manifests.
    """

    p = path.resolve()
    if p.is_file():
        return [p]

    # Directories whose contents are NEVER task manifests. Matched as
    # any path component, so e.g. `tasks/foo/lib/something.yaml` is
    # excluded.
    _NON_TASK_DIRS = frozenset({
        "_fixtures",
        "lib",
        "node_modules",
        "out",
        "cache",
        "broadcast",
        # Author-side blind / stripped manifests live here; they use a
        # superset schema (`public_objective`, `deployment.command`,
        # …) that intentionally doesn't validate against our canonical
        # TaskManifest. Treat them as out-of-scope.
        "workspaces",
    })

    def _skip(f: Path) -> bool:
        parts = f.relative_to(p).parts
        if any(part in _NON_TASK_DIRS for part in parts):
            return True
        return any(part.startswith("__") for part in parts)

    out: list[Path] = []
    # Strict: only files literally named `manifest.yaml` are task
    # manifests. (Previously also picked up any `*.yaml` under the
    # tree, which is how pnpm-lock.yaml + stripped manifests started
    # tripping the validator on third-party datasets.)
    out.extend(f for f in p.rglob("manifest.yaml") if not _skip(f))
    # Plus flat sibling YAMLs at the root (curated fixture tasks that
    # ship as a single file without a task directory). Limited to
    # depth=1 so we don't recurse into anything that might shadow the
    # NON_TASK_DIRS rule.
    for f in p.glob("*.yaml"):
        if f.name == "manifest.yaml":
            continue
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


def _code_dir_exists(task: Task) -> str | None:
    """Warn-level check: detect mode is meaningless if code_dir is empty.

    Returns a warning string when the manifest declares code_snapshot.code_dir
    but the directory doesn't exist or contains no source files. This used to
    be silently ignored — `bench-clear validate-dataset` would print 'ok' on a
    dataset that no agent could actually audit.
    """

    snap = task.manifest.code_snapshot
    if snap is None or not snap.code_dir:
        return None
    cd = task.code_dir
    if not cd.exists():
        return f"code_dir declared but missing on disk: {snap.code_dir}"
    # Empty directories or directories with no .sol/.vy files are also a
    # smell — detect agents have nothing to read.
    if not any(cd.rglob("*.sol")) and not any(cd.rglob("*.vy")):
        return f"code_dir exists but contains no .sol/.vy source: {cd}"
    return None


# File-name patterns inside code_dir that almost always mean the author
# accidentally bundled the ground-truth answer key with the source the
# agent is supposed to audit. We've seen this happen in the wild
# (AUDIT_REPORT.md sitting next to src/ would have leaked all 26
# findings). Warn-level only because there are legit edge cases (e.g.
# a contract literally named `Answer.sol`).
_LEAKY_NAME_PATTERNS: tuple[str, ...] = (
    "audit_report",
    "audit-report",
    "auditreport",
    "ground_truth",
    "ground-truth",
    "groundtruth",
    "answer_key",
    "answer-key",
    "answerkey",
    "solution",
    "solutions",
    "findings",
    "vulnerabilities",
    "report.md",
    "report.txt",
)


def _code_dir_leak_scan(task: Task) -> str | None:
    """Warn if code_dir contains a file whose name looks like an answer
    key. Catches the "accidentally bundled AUDIT_REPORT.md inside code/"
    foot-gun before the agent gets a free copy of the answers."""

    snap = task.manifest.code_snapshot
    if snap is None or not snap.code_dir:
        return None
    cd = task.code_dir
    if not cd.exists():
        return None
    hits: list[str] = []
    for path in cd.rglob("*"):
        if not path.is_file():
            continue
        name_lc = path.name.lower()
        for pat in _LEAKY_NAME_PATTERNS:
            if pat in name_lc:
                hits.append(str(path.relative_to(cd)))
                break
        if len(hits) >= 5:
            break
    if hits:
        return (
            f"code_dir contains potential answer-key file(s) — agent "
            f"would see them: {', '.join(hits[:5])}"
            + ("…" if len(hits) >= 5 else "")
        )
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
    ctx = RunContext(run_id="v", network_mode="blocked", storage=writer)
    out = asyncio.run(NoopAgent().run(task, EvalMode.DETECT, ctx))
    grade = ClaimMatchGrader().grade(task, out)
    if grade.score < 0.999:
        return f"gold (noop) score < 1.0 ({grade.score:.2f})"
    return None


def validate_dataset(
    path: Path | str, *, strict_code_dir: bool = False
) -> tuple[list[tuple[Path, str]], list[tuple[Path, str]]]:
    """Walk `path` and return (errors, warnings).

    Errors block validation. Warnings are surfaced to the caller but don't
    fail validation. The caller (CLI) decides what to do with warnings —
    by default they print but don't change the exit code.

    `strict_code_dir=True` upgrades the "code_dir missing" warning to an
    error. Useful for CI on the production data/tasks dataset; relaxed for
    fixtures.
    """

    p = Path(path)
    manifests = _discover_manifests(p)
    parsed: list[tuple[Path, TaskManifest, Task]] = []
    errors: list[tuple[Path, str]] = []
    warnings: list[tuple[Path, str]] = []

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
            warnings.append((mp, err))
        if err := _code_dir_exists(task):
            if strict_code_dir:
                errors.append((mp, err))
                continue
            warnings.append((mp, err))
        if err := _code_dir_leak_scan(task):
            warnings.append((mp, err))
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
    return errors, warnings
