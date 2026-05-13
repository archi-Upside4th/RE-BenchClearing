"""E.2 contamination-check automation.

Compare each incident's transaction block timestamp against per-model cutoff
dates from `configs/models.yaml`. Emits per-model split files.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import yaml

from bench_clear.data.manifest import EvaluationResults, TaskManifest, dump_manifest, load_manifest


@dataclass(slots=True)
class ModelCutoff:
    model: str
    cutoff_date: datetime  # UTC midnight assumed


def load_model_cutoffs(models_yaml_path: str | Path) -> list[ModelCutoff]:
    raw = yaml.safe_load(Path(models_yaml_path).read_text(encoding="utf-8")) or {}
    out: list[ModelCutoff] = []
    for name, cfg in (raw.get("models") or {}).items():
        cutoff = cfg.get("cutoff_date")
        if not cutoff:
            continue
        dt = datetime.fromisoformat(cutoff).replace(tzinfo=UTC)
        out.append(ModelCutoff(model=name, cutoff_date=dt))
    return out


def annotate_contamination(
    manifest_path: Path,
    cutoffs: list[ModelCutoff],
    *,
    incident_timestamp: datetime,
) -> TaskManifest:
    """Update `manifest.evaluation_results.contamination_free_for` and rewrite YAML."""

    m = load_manifest(manifest_path)
    free_for = [c.model for c in cutoffs if incident_timestamp > c.cutoff_date]
    er = m.evaluation_results or EvaluationResults()
    er.contamination_free_for = sorted(set(er.contamination_free_for + free_for))
    m.evaluation_results = er
    dump_manifest(m, manifest_path)
    return m


def emit_split_for_model(
    dataset_root: Path,
    model: str,
    out_path: Path,
) -> list[str]:
    """Write a split YAML listing every task in `dataset_root` that's contamination_free_for `model`."""

    ids: list[str] = []
    for mp in dataset_root.rglob("manifest.yaml"):
        m = load_manifest(mp)
        er = m.evaluation_results
        if er and model in er.contamination_free_for:
            ids.append(m.incident_id)
    out_path.write_text(yaml.safe_dump({"split": sorted(ids)}, sort_keys=False, allow_unicode=True))
    return sorted(ids)
