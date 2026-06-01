"""Append-only JSONL run storage with file-level locking.

No SQLite index — we keep things simple and re-derive views via pandas on demand.
"""

from __future__ import annotations

import json
import os
import threading
from collections.abc import Callable, Iterable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from filelock import FileLock

from bench_clear.core.paths import jsonl_dir


def _json_default(obj: Any) -> Any:
    """Coerce non-JSON-native objects to strings.

    Without this, payloads carrying `Path`, `datetime`, `Decimal`, or numpy
    scalars (which agents often inject via metadata) raise `TypeError`
    inside `json.dumps`, so `write_event` aborts mid-event with no
    `run_end` and no diagnostic. `str(obj)` is the least surprising
    fallback for diagnostics; downstream readers were already tolerant.
    """

    if isinstance(obj, Path):
        return str(obj)
    if hasattr(obj, "isoformat"):  # datetime / date
        return obj.isoformat()
    if hasattr(obj, "item"):  # numpy scalar
        try:
            return obj.item()
        except Exception:  # noqa: BLE001
            pass
    return str(obj)


class JsonlWriter:
    """Process- and thread-safe append-only writer for a single run_id."""

    def __init__(self, run_id: str, *, base_dir: Path | str | None = None) -> None:
        base = Path(base_dir) if base_dir else jsonl_dir()
        base.mkdir(parents=True, exist_ok=True)
        self.run_id = run_id
        self.path = base / f"{run_id}.jsonl"
        self._lock = FileLock(str(self.path) + ".lock")
        self._tlock = threading.Lock()
        # Optional fan-out hook: every successful `write_event` invokes
        # each subscriber with `(event_type, payload)` AFTER the line
        # is flushed to disk. Used by the live dashboard to advance its
        # phase state machine without polling the JSONL file. Failures
        # in subscribers are swallowed — the canonical event log must
        # not be held hostage to a UI hiccup.
        self._subscribers: list[Callable[[str, dict[str, Any]], None]] = []

    def subscribe(self, callback: Callable[[str, dict[str, Any]], None]) -> None:
        """Register a callback fired on every successful `write_event`.

        Subscriber exceptions are caught and discarded so a buggy UI
        layer can't corrupt the canonical event stream. Order is
        registration order. No de-duplication — callers may register
        the same callable twice if they really want that.
        """

        self._subscribers.append(callback)

    def write_event(self, event_type: str, payload: dict[str, Any]) -> None:
        """Append one event. Adds ts (UTC ISO 8601) and run_id automatically.

        Durability: each line is flushed + fsync'd before the file handle
        closes. This widens the SIGKILL window slightly but guarantees the
        line is on disk before the next event runs — important for crash
        debugging (otherwise the page cache loses the tail and the run
        appears to have completed earlier than it did).

        Serialization: non-JSON-native payload values (Path, datetime,
        numpy scalars) are coerced to strings via `_json_default` so a
        rogue value doesn't crash the writer and leave the run with no
        `run_end` marker.
        """

        record = {
            "ts": datetime.now(UTC).isoformat(),
            "run_id": self.run_id,
            "event_type": event_type,
            "payload": payload,
        }
        line = (
            json.dumps(record, ensure_ascii=False, default=_json_default) + "\n"
        )
        with self._tlock, self._lock:
            with self.path.open("a", encoding="utf-8") as f:
                f.write(line)
                f.flush()
                # fsync can be expensive on some filesystems; bench-clear
                # writes O(10) events per run so the cost is negligible
                # relative to LLM calls.
                os.fsync(f.fileno())
        # Fan-out AFTER the durable write so subscribers always see a
        # superset of what's on disk. Per-subscriber exception isolation
        # — a single buggy callback can't crash subsequent ones.
        for cb in self._subscribers:
            try:
                cb(event_type, payload)
            except Exception:  # noqa: BLE001
                pass


def read_run(run_id: str, *, base_dir: Path | str | None = None) -> Iterator[dict[str, Any]]:
    """Yield events for a given run_id, skipping malformed lines with a stderr warning."""

    import sys

    base = Path(base_dir) if base_dir else jsonl_dir()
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

    base = Path(base_dir) if base_dir else jsonl_dir()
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
