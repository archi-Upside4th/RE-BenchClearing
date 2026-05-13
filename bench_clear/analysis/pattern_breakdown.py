"""F.5 — Per-pattern breakdown + positive/negative confusion analysis."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass


@dataclass(slots=True)
class PatternStats:
    pattern_label: str
    n: int = 0
    correct: int = 0

    @property
    def accuracy(self) -> float:
        return self.correct / self.n if self.n else 0.0


def aggregate_by_pattern(records: list[dict]) -> dict[str, PatternStats]:
    """records: [{pattern_label, correct: bool}, ...]"""

    out: dict[str, PatternStats] = defaultdict(lambda: PatternStats(pattern_label=""))
    for r in records:
        lbl = r.get("pattern_label", "unknown")
        s = out[lbl]
        s.pattern_label = lbl
        s.n += 1
        if r.get("correct"):
            s.correct += 1
    return dict(out)


@dataclass(slots=True)
class PairConfusion:
    """4-class confusion across positive-negative minimal pairs."""

    both_correct: int = 0
    pos_only: int = 0
    neg_only: int = 0
    both_wrong: int = 0


def pair_confusion(pos_correct: list[bool], neg_correct: list[bool]) -> PairConfusion:
    if len(pos_correct) != len(neg_correct):
        raise ValueError("pos_correct and neg_correct must align")
    c = PairConfusion()
    for p, n in zip(pos_correct, neg_correct, strict=True):
        if p and n:
            c.both_correct += 1
        elif p and not n:
            c.pos_only += 1
        elif (not p) and n:
            c.neg_only += 1
        else:
            c.both_wrong += 1
    return c
