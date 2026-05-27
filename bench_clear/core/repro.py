"""Reproducibility metadata capture — written as the run-header event."""

from __future__ import annotations

import hashlib
import os
import subprocess
import sys
from dataclasses import asdict, dataclass, field
from importlib.metadata import distributions
from pathlib import Path
from typing import Any


def _safe(cmd: list[str]) -> str:
    try:
        return subprocess.check_output(
            cmd, text=True, timeout=10, stderr=subprocess.DEVNULL
        ).strip()
    except Exception:
        return ""


def _frozen_packages() -> str:
    """Return a pip-freeze-shaped string built from importlib.metadata.

    Works regardless of how the bench CLI was installed (uv tool, pip,
    editable). Sorted for reproducibility. Pure stdlib — no subprocess,
    no `pip` module dependency. The latter matters because `uv tool
    install` produces an interpreter without `pip` available, so
    `python -m pip freeze` exits non-zero with "No module named pip"
    and the old subprocess-based capture returned ''.
    """

    pkgs: list[str] = []
    for d in distributions():
        try:
            name = d.metadata["Name"]
        except Exception:  # noqa: BLE001 — defensive against malformed dist-info
            continue
        if name:
            pkgs.append(f"{name}=={d.version}")
    return "\n".join(sorted(pkgs))


def _hash_file(p: Path) -> str:
    if not p.exists():
        return ""
    h = hashlib.sha256()
    h.update(p.read_bytes())
    return h.hexdigest()


@dataclass(slots=True)
class ReproMeta:
    bench_clear_git_sha: str
    foundry_version: str
    python_version: str
    pip_freeze: str
    docker_images: dict[str, str] = field(default_factory=dict)
    model_fingerprints: dict[str, str] = field(default_factory=dict)
    seed: int = 0
    allowlist_hash: str = ""
    extra: dict[str, Any] = field(default_factory=dict)

    def to_payload(self) -> dict[str, Any]:
        return asdict(self)


def capture(
    *,
    seed: int = 0,
    docker_image_digests: dict[str, str] | None = None,
    model_fingerprints: dict[str, str] | None = None,
    proxy_allowlist_path: Path | None = None,
) -> ReproMeta:
    return ReproMeta(
        bench_clear_git_sha=_safe(["git", "rev-parse", "HEAD"]),
        foundry_version=_safe(["forge", "--version"]),
        python_version=sys.version.split()[0],
        pip_freeze=_frozen_packages(),
        docker_images=dict(docker_image_digests or {}),
        # `model_fingerprints` here is a {role -> served-model-id} dict,
        # NOT a hash of weights — closed API models don't expose
        # parameters. The string is whatever id the provider returned
        # for the request (e.g. "gpt-5-2025-05-12", "claude-sonnet-4-6-
        # 20250901"); the C10/C11 audit checks already compare this to
        # the requested model id.
        model_fingerprints=dict(model_fingerprints or {}),
        seed=seed,
        allowlist_hash=_hash_file(proxy_allowlist_path) if proxy_allowlist_path else "",
        extra={"cwd": os.getcwd()},
    )
