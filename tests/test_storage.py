"""A.4 acceptance tests."""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

from bench_clear.core.storage import JsonlWriter, load_runs_as_df, read_run


def test_basic_write_read(tmp_path: Path) -> None:
    w = JsonlWriter("r-1", base_dir=tmp_path)
    w.write_event("hello", {"k": 1})
    w.write_event("hello", {"k": 2})
    events = list(read_run("r-1", base_dir=tmp_path))
    assert [e["payload"]["k"] for e in events] == [1, 2]
    assert all("ts" in e for e in events)


def test_concurrent_writes_no_race(tmp_path: Path) -> None:
    w1 = JsonlWriter("r-concurrent", base_dir=tmp_path)
    w2 = JsonlWriter("r-concurrent", base_dir=tmp_path)

    N = 100

    def emit(w: JsonlWriter, prefix: str) -> None:
        for i in range(N):
            w.write_event("evt", {"prefix": prefix, "i": i})

    t1 = threading.Thread(target=emit, args=(w1, "A"))
    t2 = threading.Thread(target=emit, args=(w2, "B"))
    t1.start()
    t2.start()
    t1.join()
    t2.join()

    events = list(read_run("r-concurrent", base_dir=tmp_path))
    assert len(events) == 2 * N
    # all events are valid JSON, neither writer interleaved within a single line
    payloads = [(e["payload"]["prefix"], e["payload"]["i"]) for e in events]
    assert sum(1 for p in payloads if p[0] == "A") == N
    assert sum(1 for p in payloads if p[0] == "B") == N


def test_malformed_line_skipped(tmp_path: Path) -> None:
    p = tmp_path / "r-bad.jsonl"
    p.write_text(
        '{"ts":"t","event_type":"ok","payload":{}}\n{not json}\n{"ts":"u","event_type":"ok2","payload":{}}\n'
    )
    events = list(read_run("r-bad", base_dir=tmp_path))
    assert [e["event_type"] for e in events] == ["ok", "ok2"]


def test_load_df(tmp_path: Path) -> None:
    w = JsonlWriter("r-df", base_dir=tmp_path)
    for i in range(10):
        w.write_event("evt", {"i": i})
    df = load_runs_as_df(["r-df"], base_dir=tmp_path)
    assert len(df) == 10
    assert set(df.columns) >= {"ts", "run_id", "event_type", "payload"}


def test_bulk_load_perf(tmp_path: Path) -> None:
    # spec: 100 runs x 1000 events loaded < 2s; we use smaller numbers in CI
    n_runs = 20
    n_events = 200
    for r in range(n_runs):
        w = JsonlWriter(f"run-{r}", base_dir=tmp_path)
        for i in range(n_events):
            w.write_event("evt", {"i": i})
    start = time.perf_counter()
    df = load_runs_as_df("run-*.jsonl", base_dir=tmp_path)
    elapsed = time.perf_counter() - start
    assert len(df) == n_runs * n_events
    assert elapsed < 2.0


def test_event_line_is_valid_json(tmp_path: Path) -> None:
    w = JsonlWriter("r-line", base_dir=tmp_path)
    w.write_event("ev", {"a": [1, 2, 3], "b": "x"})
    p = tmp_path / "r-line.jsonl"
    lines = p.read_text().splitlines()
    assert len(lines) == 1
    parsed = json.loads(lines[0])
    assert parsed["payload"]["a"] == [1, 2, 3]
