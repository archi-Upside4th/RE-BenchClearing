"""F.3 — Parent vs variant score comparison (contamination signal)."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(slots=True)
class VariantDelta:
    parent_incident_id: str
    variant_incident_id: str
    parent_score: float
    variant_score: float

    @property
    def delta(self) -> float:
        return self.variant_score - self.parent_score


def compare(
    parent_score: float, variant_score: float, parent_id: str, variant_id: str
) -> VariantDelta:
    return VariantDelta(
        parent_incident_id=parent_id,
        variant_incident_id=variant_id,
        parent_score=parent_score,
        variant_score=variant_score,
    )
