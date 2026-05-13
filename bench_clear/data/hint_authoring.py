"""E.5 — Hint authoring helpers.

Hints are stored on the manifest itself (single source of truth). This module
only validates / normalises hint blocks; the actual content is human-authored.
"""

from __future__ import annotations

from collections.abc import Iterable

from bench_clear.data.manifest import Hint, TaskManifest

VALID_LEVELS: tuple[str, ...] = (
    "full_disclosure",
    "contract_hint",
    "code_only",
    "minimal",
)


def validate_hints(hints: Iterable[Hint]) -> None:
    for h in hints:
        if h.level not in VALID_LEVELS:
            raise ValueError(f"invalid hint level: {h.level!r}")
        if not h.content.strip():
            raise ValueError("hint content must be non-empty")


def attach_hints(manifest: TaskManifest, hints: list[Hint]) -> TaskManifest:
    validate_hints(hints)
    manifest.hints = list(hints)
    return manifest
