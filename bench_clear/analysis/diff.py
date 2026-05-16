"""Side-by-side diff of two runs.

Useful for "did this prompt tweak help?" / "did the new model do better?"
investigations. Reads two JSONL run files, builds the same per-run
summary `show.py` uses, and prints a 2-column comparison highlighting
where the runs diverge.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from rich.console import Console
from rich.table import Table

from bench_clear.analysis.show import _load_events, _summary


# Fields shown in the diff, in display order. Tuples are (key, label).
_HEADER_FIELDS: tuple[tuple[str, str], ...] = (
    ("task", "task"),
    ("agent", "agent"),
    ("model", "model"),
    ("mode", "mode"),
    ("input_tokens", "tokens in"),
    ("output_tokens", "tokens out"),
    ("reasoning_tokens", "reasoning"),
    ("cached_tokens", "cached"),
    ("latency_s", "latency (s)"),
    ("label", "label"),
    ("score", "score"),
    ("matched_count", "judges matched"),
    ("n_active", "judges active"),
    ("tp_findings", "TP findings"),
    ("fn_findings", "FN findings"),
    ("fp_findings_estimate", "FP estimate"),
    ("poc_status", "poc_status"),
    ("captured_pct", "captured %"),
    ("drained_pct", "drained %"),
)


def _fmt(v: Any) -> str:
    if v is None:
        return "—"
    if isinstance(v, float):
        return f"{v:.3f}" if abs(v) < 10 else f"{v:.1f}"
    return str(v)


def diff_runs(path_a: Path, path_b: Path, console: Console | None = None) -> None:
    """Render a side-by-side comparison of two run JSONLs."""

    console = console or Console()
    sa = _summary(_load_events(path_a))
    sb = _summary(_load_events(path_b))

    table = Table(
        title=f"diff: {path_a.stem}  vs  {path_b.stem}",
        header_style="bold",
        title_style="bold",
    )
    table.add_column("field", style="cyan", no_wrap=True)
    table.add_column(path_a.stem, overflow="fold")
    table.add_column(path_b.stem, overflow="fold")
    table.add_column("Δ", style="bold")

    for key, label in _HEADER_FIELDS:
        va = sa.get(key)
        vb = sb.get(key)
        if va is None and vb is None:
            continue
        delta = ""
        if isinstance(va, int | float) and isinstance(vb, int | float):
            d = vb - va
            if abs(d) > 1e-9:
                arrow = "↑" if d > 0 else "↓"
                style = "green" if d > 0 else "red"
                # For latency / token counts, "up" is bad — but the
                # arrow + delta is enough; the user can decide.
                delta = f"[{style}]{arrow} {abs(d):.3f}[/{style}]" if isinstance(d, float) else f"[{style}]{arrow} {abs(d)}[/{style}]"
        elif va != vb:
            delta = "[yellow]≠[/yellow]"
        table.add_row(label, _fmt(va), _fmt(vb), delta)

    console.print()
    console.print(table)

    # If both have per-judge breakdowns, also show a small side-by-side.
    pa = sa.get("per_backend") or []
    pb = sb.get("per_backend") or []
    if pa or pb:
        jt = Table(
            title="judge verdicts",
            header_style="bold",
            title_style="bold",
        )
        jt.add_column("judge", style="cyan")
        jt.add_column(path_a.stem)
        jt.add_column(path_b.stem)
        all_models = sorted({e.get("backend", "?") for e in (pa + pb)})
        index_a = {e.get("backend"): e for e in pa}
        index_b = {e.get("backend"): e for e in pb}
        for m in all_models:
            ea = index_a.get(m, {})
            eb = index_b.get(m, {})
            jt.add_row(
                m,
                _fmt(ea.get("verdict") or ea.get("matched")),
                _fmt(eb.get("verdict") or eb.get("matched")),
            )
        console.print()
        console.print(jt)


__all__ = ["diff_runs"]
