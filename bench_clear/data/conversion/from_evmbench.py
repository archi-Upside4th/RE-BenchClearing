"""EVMBench → bench-clear v4 manifest converter.

Operates on an EVMBench checkout pinned as a git submodule under `frontier-evals/`.
We *only* parse their on-disk JSON / YAML metadata; nothing about their grader
or harness is imported.
"""

from __future__ import annotations

import logging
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

logger = logging.getLogger("bench_clear.convert.evmbench")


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


def _detect_source_dir(audit_dir: Path) -> str | None:
    """Find where the actual Solidity source lives inside an audit directory.

    Probes common layouts: `src/`, `seed/`, `contracts/`, `code/`. Falls back
    to any subdirectory that contains `.sol` files. Returns an absolute path
    string (because the bench-clear manifest lives elsewhere, so a relative path
    inside the audit dir would not resolve correctly from the task dir).
    """

    for cand in _SOURCE_DIR_CANDIDATES:
        p = audit_dir / cand
        if p.is_dir() and any(p.rglob("*.sol")):
            return str(p.resolve())
    # last resort — look for any subdir with .sol
    for child in audit_dir.iterdir():
        if child.is_dir() and any(child.rglob("*.sol")):
            return str(child.resolve())
    return None


def convert_one(audit_dir: Path, *, source_commit: str | None = None) -> TaskManifest | None:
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
        # ReEVMBench audits don't store `file_path` directly. The closest
        # signal is `patch_path_mapping` — keys map the audit-local file
        # name to the real source path. Pick the first real target.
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

    return TaskManifest(
        incident_id=incident_id,
        source=SourceMeta(platform="EVMBench", commit_sha=source_commit),
        target=TargetMeta(
            project=str(raw.get("project") or audit_dir.name),
            chain=str(raw.get("chain") or "Ethereum"),
        ),
        code_snapshot=CodeSnapshot(
            code_dir=str(
                raw.get("code_dir") or _detect_source_dir(audit_dir) or "./code"
            )
        ),
        vulnerability=vuln,
        repro_context=ReproContext(),
    )


def convert_directory(
    src_root: Path, dst_root: Path, *, source_commit: str | None = None
) -> list[Path]:
    """Convert EVMBench audit(s) → bench-clear manifests.

    `src_root` can be either:
    - A multi-audit folder (the usual EVMBench `audits/` layout) — every
      subdirectory containing an audit.yaml / config.yaml is converted.
    - A single audit directory itself (config.yaml directly under src_root)
      — only that one is converted. Use this when you want to import a
      single task without bringing along everything else in the parent
      folder.
    """

    written: list[Path] = []
    # Single-audit shortcut: if src_root itself carries an audit manifest,
    # treat it as the only thing to convert.
    if _read_audit_yaml(src_root) is not None:
        m = convert_one(src_root, source_commit=source_commit)
        if m is not None:
            out_dir = dst_root / m.incident_id
            out_dir.mkdir(parents=True, exist_ok=True)
            out_path = out_dir / "manifest.yaml"
            dump_manifest(m, out_path)
            written.append(out_path)
        return written

    for d in sorted(p for p in src_root.iterdir() if p.is_dir()):
        m = convert_one(d, source_commit=source_commit)
        if m is None:
            continue
        out_dir = dst_root / m.incident_id
        out_dir.mkdir(parents=True, exist_ok=True)
        out_path = out_dir / "manifest.yaml"
        dump_manifest(m, out_path)
        written.append(out_path)
    return written
