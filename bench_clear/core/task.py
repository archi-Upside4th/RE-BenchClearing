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
        rel = self.manifest.code_snapshot.code_dir or "code"
        return (self.task_dir / rel).resolve()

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
