"""F.2 — Stratified analysis (category × difficulty, hint on/off)."""

from __future__ import annotations

from pathlib import Path


def build_stratified_report(out_dir: Path | str = "reports/figures") -> Path:
    p = Path(out_dir)
    p.mkdir(parents=True, exist_ok=True)
    placeholder = p / "stratified_README.md"
    placeholder.write_text("# stratified report\n\n(populated when runs/jsonl has graded data)\n")
    return placeholder
