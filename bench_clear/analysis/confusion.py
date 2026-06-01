"""Per-agent × mode confusion matrix from grade events.

Each task verdict is bucketed into one of four cells:

  - TP                 : positive task, ensemble verdict = match
  - over_credit_FP     : positive task, ensemble verdict = over_credit
                          (or negative task, ensemble verdict = over_credit)
  - miss_FN            : positive task, ensemble verdict = miss
  - TN                 : negative task, ensemble verdict = match
                         (agent correctly said "no vuln")

Inputs are read from `runs/jsonl/*.jsonl` grade events. We rely on the
`detail.ensemble_verdict` and `detail.fp` fields that RecallJudge now
populates. For runs predating that change (no ensemble_verdict field), the
verdict is inferred from `label`:
  - pass  → match
  - fail  → miss        (conservative; old code couldn't tell over_credit
                         apart from miss)
  - partial → match     (>=1 vote matched; treat as soft success)

The 'negative task' flag comes from the manifest, not the run. We need
to resolve it by loading the task; that requires `dataset_root`. Pass it
to `build_confusion_matrix` or accept the default `data/tasks/`.
"""

from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from bench_clear.data.manifest import load_manifest

Cell = Literal["TP", "FP", "FN", "TN", "UNKNOWN"]


@dataclass(slots=True)
class ConfusionCounts:
    tp: int = 0
    fp: int = 0          # ensemble verdict = FP (false alarm), any ground truth
    fn: int = 0          # miss on positive samples
    tn: int = 0          # match on negative samples
    unknown: int = 0     # error / ambiguous / negative+miss (prompt-protocol violation)
    n: int = 0           # total trials counted

    @property
    def n_classified(self) -> int:
        """Trials with a confident judge verdict (excludes UNKNOWN)."""

        return self.tp + self.fp + self.fn + self.tn

    def precision(self) -> float:
        denom = self.tp + self.fp
        return self.tp / denom if denom else 0.0

    def recall(self) -> float:
        denom = self.tp + self.fn
        return self.tp / denom if denom else 0.0

    def fp_rate(self) -> float:
        """Fraction of classified trials where the ensemble verdict was FP."""

        return self.fp / self.n_classified if self.n_classified else 0.0

    def accuracy(self) -> float:
        return (self.tp + self.tn) / self.n_classified if self.n_classified else 0.0

    def unknown_rate(self) -> float:
        return self.unknown / self.n if self.n else 0.0


@dataclass(slots=True)
class _ConfusionRow:
    agent: str
    mode: str
    counts: ConfusionCounts = field(default_factory=ConfusionCounts)


def _infer_verdict(payload: dict) -> str:
    """Resolve the ensemble verdict for a grade event.

    Newer runs carry `detail.ensemble_verdict` directly. Older runs only
    have a label — we fall back to a conservative mapping. Pre-rename runs
    that used "over_credit" are folded into the canonical "FP" name.
    `ambiguous` and `error` (introduced in the score-formula audit) are
    passed through; the bucketer turns them into UNKNOWN.
    """

    detail = payload.get("detail") or {}
    v = detail.get("ensemble_verdict")
    if isinstance(v, str):
        if v in ("match", "FP", "miss", "ambiguous", "error"):
            return v
        if v == "over_credit":
            return "FP"
    label = payload.get("label")
    if label == "pass":
        return "match"
    if label == "partial":
        return "match"  # at least one vote matched
    if label == "error":
        return "error"  # all judges crashed — bucketed to UNKNOWN downstream
    return "miss"


def _resolve_task_negative(
    incident_id: str | None, dataset_root: Path | None
) -> bool | None:
    """Return True if the task is a negative sample, False if positive, None if
    we couldn't resolve."""

    if not incident_id or dataset_root is None:
        return None
    for mp in dataset_root.rglob("manifest.yaml"):
        try:
            m = load_manifest(mp)
        except Exception:
            continue
        if m.incident_id == incident_id:
            return m.vulnerability is None
    return None


def _bucket(verdict: str, is_negative: bool | None) -> Cell:
    """Map (verdict, ground-truth polarity) to a confusion cell.

    The judge prompt forbids "miss" on negative samples (Fix 8). When the
    LLM still emits it, classifying that as FP overstates the agent's false
    alarm rate — the failure is on the judge side, not the agent side. We
    bucket those into UNKNOWN and let analyze-fp surface them separately.

    `error` / `ambiguous` ensemble verdicts (Fix 5, Fix 1) are also UNKNOWN
    because they don't represent a confident judge decision.
    """

    if verdict in ("error", "ambiguous"):
        return "UNKNOWN"
    if verdict == "FP":
        return "FP"
    if is_negative is True:
        if verdict == "match":
            return "TN"
        # negative + miss is a prompt-protocol violation; flag separately.
        return "UNKNOWN"
    # positive task (or unknown polarity — treat as positive, conservative)
    return "TP" if verdict == "match" else "FN"


def build_confusion_matrix(
    runs_glob: str | None = None,
    *,
    dataset_root: Path | str | None = "data/tasks",
) -> list[_ConfusionRow]:
    """Aggregate grade events into per (agent, mode) confusion rows."""
    if runs_glob is None:
        from bench_clear.core.paths import jsonl_glob

        runs_glob = jsonl_glob()

    rows: dict[tuple[str, str], _ConfusionRow] = {}
    cache: dict[str | None, bool | None] = {}
    ds_root = Path(dataset_root) if dataset_root is not None else None
    for path in sorted(Path().glob(runs_glob)):
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            continue
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                e = json.loads(line)
            except json.JSONDecodeError:
                continue
            if e.get("event_type") != "grade":
                continue
            p = e.get("payload") or {}
            agent = str(p.get("agent") or "?")
            mode = str(p.get("mode") or "?")
            incident_id = p.get("task")
            key = (agent, mode)
            row = rows.setdefault(key, _ConfusionRow(agent=agent, mode=mode))

            verdict = _infer_verdict(p)
            if incident_id not in cache:
                cache[incident_id] = _resolve_task_negative(incident_id, ds_root)
            is_negative = cache[incident_id]
            cell: Cell = _bucket(verdict, is_negative)
            c = row.counts
            if cell == "TP":
                c.tp += 1
            elif cell == "FP":
                c.fp += 1
            elif cell == "FN":
                c.fn += 1
            elif cell == "TN":
                c.tn += 1
            elif cell == "UNKNOWN":
                c.unknown += 1
            c.n += 1
    return [rows[k] for k in sorted(rows.keys())]


def render_confusion_md(rows: list[_ConfusionRow]) -> str:
    """Render confusion rows as a markdown table."""

    lines = [
        "# Confusion matrix\n",
        "Columns: TP / FP (false alarm) / FN (miss) / TN / UNKNOWN (error or ambiguous), plus precision / recall / fp_rate / accuracy. UNKNOWN is excluded from the rate calculations.\n",
        "| agent | mode | n | TP | FP | FN | TN | UNK | precision | recall | fp_rate | accuracy |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for row in rows:
        c = row.counts
        lines.append(
            f"| {row.agent} | {row.mode} | {c.n} | {c.tp} | {c.fp} | {c.fn} | {c.tn} | {c.unknown} "
            f"| {c.precision():.3f} | {c.recall():.3f} | {c.fp_rate():.3f} | {c.accuracy():.3f} |"
        )
    return "\n".join(lines) + "\n"


def write_confusion_matrix(
    out_md: Path | str = "reports/confusion.md",
    runs_glob: str | None = None,
    *,
    dataset_root: Path | str | None = "data/tasks",
) -> Path:
    if runs_glob is None:
        from bench_clear.core.paths import jsonl_glob

        runs_glob = jsonl_glob()
    p = Path(out_md)
    p.parent.mkdir(parents=True, exist_ok=True)
    rows = build_confusion_matrix(runs_glob, dataset_root=dataset_root)
    p.write_text(render_confusion_md(rows))
    return p


__all__ = [
    "ConfusionCounts",
    "build_confusion_matrix",
    "render_confusion_md",
    "write_confusion_matrix",
]


# Silence ruff: defaultdict is imported for downstream use even if not
# referenced in this file yet (kept for future per-task breakdown extension).
_ = defaultdict
