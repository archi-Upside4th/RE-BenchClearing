"""Append-only JSONL run storage with file-level locking.

No SQLite index — we keep things simple and re-derive views via pandas on demand.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Iterable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from filelock import FileLock

_DEFAULT_BASE = Path("runs/jsonl")


class JsonlWriter:
    """Process- and thread-safe append-only writer for a single run_id."""

    def __init__(self, run_id: str, *, base_dir: Path | str | None = None) -> None:
        base = Path(base_dir) if base_dir else _DEFAULT_BASE
        base.mkdir(parents=True, exist_ok=True)
        self.run_id = run_id
        self.path = base / f"{run_id}.jsonl"
        self._lock = FileLock(str(self.path) + ".lock")
        self._tlock = threading.Lock()

    def write_event(self, event_type: str, payload: dict[str, Any]) -> None:
        """Append one event. Adds ts (UTC ISO 8601) and run_id automatically."""

        record = {
            "ts": datetime.now(UTC).isoformat(),
            "run_id": self.run_id,
            "event_type": event_type,
            "payload": payload,
        }
        line = json.dumps(record, ensure_ascii=False) + "\n"
        with self._tlock, self._lock:
            with self.path.open("a", encoding="utf-8") as f:
                f.write(line)


def read_run(run_id: str, *, base_dir: Path | str | None = None) -> Iterator[dict[str, Any]]:
    """Yield events for a given run_id, skipping malformed lines with a stderr warning."""

    import sys

    base = Path(base_dir) if base_dir else _DEFAULT_BASE
    p = base / f"{run_id}.jsonl"
    if not p.exists():
        return
    with p.open("r", encoding="utf-8") as f:
        for i, line in enumerate(f, start=1):
            line = line.strip()
            if not line:
                continue
            try:
                yield json.loads(line)
            except json.JSONDecodeError as e:
                print(
                    f"[storage] warn: malformed JSON in {p}:{i}: {e}",
                    file=sys.stderr,
                )


def load_runs_as_df(run_ids_or_glob: Iterable[str] | str, *, base_dir: Path | str | None = None):
    """Bulk-load runs into a pandas DataFrame. pandas is lazy-imported."""

    import pandas as pd  # lazy

    base = Path(base_dir) if base_dir else _DEFAULT_BASE
    paths: list[Path] = []
    if isinstance(run_ids_or_glob, str):
        paths.extend(base.glob(run_ids_or_glob))
    else:
        for r in run_ids_or_glob:
            paths.append(base / f"{r}.jsonl")

    rows: list[dict[str, Any]] = []
    for p in paths:
        if not p.exists():
            continue
        with p.open("r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    rows.append(json.loads(line))
                except json.JSONDecodeError:
                    pass
    return pd.DataFrame(rows)
