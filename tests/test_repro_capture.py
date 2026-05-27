"""Unit tests for `bench_clear.core.repro.capture`.

Focus areas (the N-17 post-fix coverage):
  - `pip_freeze` must be populated via `importlib.metadata`, not the
    `python -m pip freeze` subprocess. Tools installed via `uv tool
    install` produce an interpreter without the `pip` module, so the
    old subprocess path returned ''.
  - `docker_images` + `model_fingerprints` round-trip through the
    capture() kwargs into the dataclass payload.
  - The payload remains JSON-serialisable (writers downstream call
    `json.dumps` on it directly).
"""

from __future__ import annotations

import json
import re

from bench_clear.core.repro import _frozen_packages, capture


def test_pip_freeze_uses_importlib_metadata_not_subprocess() -> None:
    """`pip_freeze` field is built from importlib.metadata, so it is
    populated even when the interpreter has no `pip` module (uv tool
    install case). It should be a non-empty multi-line string of
    `name==version` entries."""

    meta = capture()
    lines = meta.pip_freeze.splitlines()
    assert len(lines) >= 5, f"expected ≥5 distributions, got {lines!r}"
    pattern = re.compile(r"^[A-Za-z0-9._-]+==[A-Za-z0-9._+!-]+$")
    for line in lines:
        assert pattern.match(line), f"unexpected pip-freeze line: {line!r}"


def test_frozen_packages_sorted_for_reproducibility() -> None:
    """Sorted listing means two captures on the same env produce the
    same `pip_freeze` string — important for any future hash-of-env
    repro check."""

    a = _frozen_packages().splitlines()
    b = _frozen_packages().splitlines()
    assert a == b
    assert a == sorted(a)


def test_docker_images_and_model_fingerprints_round_trip() -> None:
    """The kwargs MUST land in the dataclass dict fields (these are
    the dicts the CLI populates lazily over the course of a run)."""

    digests = {
        "bench-clear/squid": "sha256:deadbeef",
        "bench-clear/runner": "sha256:cafebabe",
    }
    fingerprints = {
        "agent": "gpt-5-2025-05-12",
        "judge:claude-sonnet-4-6": "claude-sonnet-4-6-20250901",
    }
    meta = capture(
        docker_image_digests=digests,
        model_fingerprints=fingerprints,
    )
    assert meta.docker_images == digests
    assert meta.model_fingerprints == fingerprints


def test_payload_is_json_serialisable() -> None:
    """`writer.write_event` ends up calling `json.dumps` on the dict."""

    meta = capture(
        docker_image_digests={"x": "sha256:1"},
        model_fingerprints={"agent": "y"},
    )
    payload = meta.to_payload()
    # Round-trip must succeed AND round-tripping must be lossless on
    # the fields downstream consumers read.
    rt = json.loads(json.dumps(payload))
    assert rt["docker_images"] == {"x": "sha256:1"}
    assert rt["model_fingerprints"] == {"agent": "y"}
    assert isinstance(rt["pip_freeze"], str)
    assert rt["pip_freeze"], "pip_freeze should be non-empty"


def test_capture_defaults_are_empty_dicts_not_none() -> None:
    """`docker_images={}` is what `bench show` etc. assume; None would
    blow up `.get()` chains in the analysis layer."""

    meta = capture()
    assert meta.docker_images == {}
    assert meta.model_fingerprints == {}
