"""Task wrapper around a TaskManifest — exposes paths and prompt inputs."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from bench_clear.data.manifest import TaskManifest, load_manifest


@dataclass(slots=True)
class Task:
    manifest: TaskManifest
    task_dir: Path  # absolute path to the task directory containing manifest.yaml

    @property
    def incident_id(self) -> str:
        return self.manifest.incident_id

    @property
    def code_dir(self) -> Path:
        """Where the agent's source-under-audit lives.

        Convention: always `<task_dir>/code/`. We intentionally do NOT
        read `manifest.code_snapshot.code_dir` here — the manifest is
        the LOGICAL spec (what's the bug, what should the agent find);
        physical layout is the JOB of `--task` plus a fixed
        convention. Mixing the two leaks machine-specific paths into
        the manifest (the entire `/Users/whatda/...` debacle that
        forced us to rewrite 15 third-party manifests in May 2026 —
        all of them just pointed at `<task_dir>/code` after we
        normalized them anyway).

        Edge cases where the foundry project root is nested deeper
        (e.g. `<task_dir>/code/vault/`) are the dataset's
        responsibility to restructure or to symlink — Deploy.sh
        already owns its own cwd via `BENCH_CLEAR_CODE_DIR` in the
        shared deploy lib, so the agent's read-only source mount and
        the deploy-time foundry root can diverge cleanly without
        going through the manifest.
        """

        return (self.task_dir / "code").resolve()

    @classmethod
    def from_dir(cls, task_dir: Path | str) -> Task:
        td = Path(task_dir).resolve()
        # accept either a directory containing manifest.yaml, or the manifest file itself
        if td.is_file():
            manifest_path = td
            td = td.parent
        else:
            manifest_path = td / "manifest.yaml"
        return cls(manifest=load_manifest(manifest_path), task_dir=td)
