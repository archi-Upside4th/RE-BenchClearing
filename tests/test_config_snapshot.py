"""ExploitBench D-13 — task_manifest_yaml round-trip through show parser.

Confirms that a run_start event carrying `task_manifest_yaml` is surfaced
on the summary dict so the `bench show` header can render the config-
snapshot indicator (YES / legacy). Legacy run_start events without the
field must still parse cleanly with `task_manifest_yaml=None`.
"""

from __future__ import annotations

from bench_clear.analysis.show import _summary


def _run_start(payload: dict) -> dict:
    return {"event_type": "run_start", "payload": payload}


def test_task_manifest_yaml_round_trips() -> None:
    yaml_bytes = "incident_id: synth-001\ntarget:\n  project: synth\n"
    s = _summary(
        [
            _run_start(
                {
                    "agent": "openai-detect",
                    "task": "synth-001",
                    "mode": "detect",
                    "network": "allowed",
                    "skill": None,
                    "skill_name": None,
                    "task_manifest_yaml": yaml_bytes,
                }
            )
        ]
    )
    assert s["task_manifest_yaml"] == yaml_bytes


def test_legacy_run_without_snapshot_field() -> None:
    s = _summary(
        [
            _run_start(
                {
                    "agent": "openai-detect",
                    "task": "synth-001",
                    "mode": "detect",
                    "network": "allowed",
                }
            )
        ]
    )
    assert s["task_manifest_yaml"] is None
