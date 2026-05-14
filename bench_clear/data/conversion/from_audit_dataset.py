"""External audit-dataset → bench-clear v4 manifest converter.

Reads a directory tree of audit folders that each carry a small metadata
file (``audit.yaml`` / ``config.yaml`` / ``audit.json``) plus a Solidity
source tree, and emits a bench-clear manifest per audit. Only the
on-disk metadata is parsed — no upstream grader or harness code is
imported.
"""

from __future__ import annotations

import logging
import shutil
from pathlib import Path
from typing import Any

import yaml

from bench_clear.data.manifest import (
    Claim,
    CodeSnapshot,
    ReproContext,
    SourceMeta,
    TargetMeta,
    TaskManifest,
    VulnerabilityClaim,
    dump_manifest,
)

logger = logging.getLogger("bench_clear.convert.audit_dataset")


def _read_audit_yaml(audit_dir: Path) -> dict[str, Any] | None:
    candidates = [
        audit_dir / "audit.yaml",
        audit_dir / "config.yaml",
        audit_dir / "audit.json",
    ]
    for c in candidates:
        if c.exists():
            with c.open("r", encoding="utf-8") as f:
                return yaml.safe_load(f)  # yaml handles JSON too
    return None


_SOURCE_DIR_CANDIDATES = ("src", "seed", "contracts", "code")


def _detect_source_dir(audit_dir: Path) -> Path | None:
    """Find where the actual Solidity source lives inside an audit directory.

    Probes common layouts: `src/`, `seed/`, `contracts/`, `code/`. Falls back
    to any subdirectory that contains `.sol` files. Returns an *absolute Path*
    pointing into the source audit checkout — the caller is responsible
    for copying that tree into the task directory and recording a relative
    `code_dir` in the manifest.
    """

    for cand in _SOURCE_DIR_CANDIDATES:
        p = audit_dir / cand
        if p.is_dir() and any(p.rglob("*.sol")):
            return p.resolve()
    # last resort — look for any subdir with .sol
    for child in audit_dir.iterdir():
        if child.is_dir() and any(child.rglob("*.sol")):
            return child.resolve()
    return None


def convert_one(
    audit_dir: Path,
    *,
    source_commit: str | None = None,
    source_dir_out: Path | None = None,
) -> TaskManifest | None:
    """Build a TaskManifest from an audit directory.

    `source_dir_out`, if provided, is the (resolved, absolute) destination
    where the source tree is being copied for this task — the manifest's
    `code_dir` is then written relative to that path. When omitted, the
    manifest falls back to the legacy behaviour of recording an absolute
    path into the source checkout; the caller is then responsible for
    materialising the source on disk or accepting that downstream tools
    will read from that location. The recommended entry-point,
    `convert_directory`, always sets it.
    """
    raw = _read_audit_yaml(audit_dir)
    if not raw:
        logger.warning("no audit metadata in %s", audit_dir)
        return None

    incident_id = str(raw.get("id") or audit_dir.name)
    vulns = raw.get("vulnerabilities") or []
    must_identify: list[Claim] = []
    title = ""
    description = ""
    pattern_label = "unknown"
    for v in vulns:
        title = title or str(v.get("title") or v.get("id") or "")
        description = description or str(v.get("description") or v.get("title") or "")
        # Promote the first non-"unknown" vuln's pattern label to the top-level
        # `vulnerability.pattern_label`. Previously this stayed "unknown"
        # forever because the loop never updated the outer variable.
        if pattern_label == "unknown":
            candidate = str(
                v.get("pattern_label") or v.get("id") or v.get("category") or ""
            )
            if candidate and candidate.lower() not in ("unknown", ""):
                pattern_label = candidate
        # Most audit metadata schemas don't store `file_path` directly.
        # The closest signal is `patch_path_mapping` — keys map the
        # audit-local file name to the real source path. Pick the first
        # real target.
        file_path = str(v.get("file_path") or "")
        if not file_path:
            ppm = v.get("patch_path_mapping") or {}
            if isinstance(ppm, dict) and ppm:
                # value side is the canonical source path under the project
                file_path = next(iter(ppm.values()))
        if not file_path:
            file_path = "unknown.sol"
        must_identify.append(
            Claim(
                file_path=file_path,
                function_signature=str(
                    v.get("function") or v.get("function_signature") or v.get("test") or "f()"
                ),
                pattern_label=str(v.get("pattern_label") or v.get("id") or "unknown"),
                category=str(v.get("category") or "unknown"),
                description=str(v.get("description") or v.get("title") or ""),
            )
        )

    vuln = (
        VulnerabilityClaim(
            title=title or "unknown",
            description=description or title or "no description",
            pattern_label=pattern_label,
            impact_type=str(raw.get("impact_type") or "unknown"),
            must_identify=must_identify,
        )
        if must_identify
        else None
    )

    # Resolve code_dir. We want the manifest to carry a path *relative to
    # the task directory* — the audit's contract is that downstream tools
    # call `(task_dir / code_dir).resolve()` and find the snapshot inside
    # the task tree. The previous revision dumped an absolute source path
    # straight into the manifest, which broke that contract whenever the
    # task was moved or shared across machines.
    code_dir_raw = raw.get("code_dir")
    if code_dir_raw:
        code_dir_str = str(code_dir_raw)
    elif source_dir_out is not None:
        # We're inside `convert_directory` and the caller has already (or
        # is about to) copy the source into the task dir.
        code_dir_str = "./code"
    else:
        detected = _detect_source_dir(audit_dir)
        # Last-resort fallback for callers that don't materialise the source
        # on disk. We still emit an absolute path here for back-compat, but
        # mark it explicitly so reviewers know to fix it up.
        code_dir_str = str(detected) if detected is not None else "./code"

    return TaskManifest(
        incident_id=incident_id,
        source=SourceMeta(platform="audit-dataset", commit_sha=source_commit),
        target=TargetMeta(
            project=str(raw.get("project") or audit_dir.name),
            chain=str(raw.get("chain") or "Ethereum"),
        ),
        code_snapshot=CodeSnapshot(code_dir=code_dir_str),
        vulnerability=vuln,
        repro_context=ReproContext(),
    )


def convert_directory(
    src_root: Path, dst_root: Path, *, source_commit: str | None = None
) -> list[Path]:
    """Convert one or more audit folders → bench-clear manifests.

    `src_root` can be either:
    - A multi-audit folder (the typical `audits/` layout) — every
      subdirectory containing an audit.yaml / config.yaml is converted.
    - A single audit directory itself (config.yaml directly under src_root)
      — only that one is converted. Use this when you want to import a
      single task without bringing along everything else in the parent
      folder.
    """

    def _materialise(audit_dir: Path, out_dir: Path) -> Path | None:
        """Copy the audit's source tree into `<out_dir>/code/`.

        Returns the resolved destination on success, or None if no source
        directory could be located (the manifest will then fall back to its
        legacy behaviour).
        """

        src = _detect_source_dir(audit_dir)
        if src is None:
            return None
        dst = (out_dir / "code").resolve()
        if dst.exists():
            shutil.rmtree(dst)
        shutil.copytree(src, dst)
        return dst

    def _convert_dir(d: Path) -> Path | None:
        # We need the incident_id to decide where to copy the source, but
        # the incident_id comes from the manifest — so do a probe pass
        # without source materialisation, then a real pass after.
        probe = convert_one(d, source_commit=source_commit)
        if probe is None:
            return None
        out_dir = dst_root / probe.incident_id
        out_dir.mkdir(parents=True, exist_ok=True)
        dst_code = _materialise(d, out_dir)
        m = convert_one(
            d, source_commit=source_commit, source_dir_out=dst_code
        )
        if m is None:
            return None
        out_path = out_dir / "manifest.yaml"
        dump_manifest(m, out_path)
        return out_path

    written: list[Path] = []
    # Single-audit shortcut: if src_root itself carries an audit manifest,
    # treat it as the only thing to convert.
    if _read_audit_yaml(src_root) is not None:
        out = _convert_dir(src_root)
        if out is not None:
            written.append(out)
        return written

    for d in sorted(p for p in src_root.iterdir() if p.is_dir()):
        out = _convert_dir(d)
        if out is not None:
            written.append(out)
    return written
