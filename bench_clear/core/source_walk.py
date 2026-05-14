"""Shared task-source file walker.

Detect-mode reads sources from `task.code_dir` to build the agent's
prompt. Exploit-mode reads them for the self-check source-count and for
bind-mounting into the agent container. Both want the SAME definition of
"task source": real `.sol` / `.vy` files that the author wrote, NOT the
forge build artefacts (`out/`, `cache/`) or vendored dependencies
(`lib/`, `broadcast/`).

This module is the single source of truth for that filter. Adding a new
ignored top-level directory (e.g. `node_modules/`) means changing
`_BUILD_ARTEFACT_DIRS` here and the change propagates to every caller.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

# First-path-component directory names that aren't agent-visible source.
# Filter is exact-match on the top-level component so a contract called
# `Vault.sol` that happens to live elsewhere isn't accidentally hidden.
_BUILD_ARTEFACT_DIRS: frozenset[str] = frozenset(
    {
        "out",          # forge build output (json artefacts)
        "cache",        # forge per-contract cache (dir-as-file names —
                        # causes IsADirectoryError on read_text if not
                        # filtered out)
        "lib",          # vendored deps (forge-std, OpenZeppelin, ...)
        "broadcast",    # forge script broadcast receipts
        "node_modules", # npm vendored deps (hardhat tasks)
    }
)

# File extensions we consider "task source". Solidity primary, Vyper as a
# concession to a handful of historic incidents.
_SOURCE_EXTS: frozenset[str] = frozenset({".sol", ".vy"})


def is_task_source(code_dir: Path, path: Path) -> bool:
    """Is `path` a real, agent-visible source file under `code_dir`?

    True iff:
      - `path` is a regular file (NOT a directory — forge cache stores
        per-contract entries as directories named like the .sol file),
      - its extension is `.sol` or `.vy`,
      - its first path component relative to `code_dir` is not in
        `_BUILD_ARTEFACT_DIRS`.

    Caller is expected to have already walked the tree (e.g. via
    `rglob('*.sol')`) — this filter is applied per-hit.
    """

    if not path.is_file():
        return False
    if path.suffix not in _SOURCE_EXTS:
        return False
    try:
        rel = path.relative_to(code_dir)
    except ValueError:
        # Walker yielded something outside the code_dir tree — bail out.
        return False
    parts = rel.parts
    if not parts:
        return False
    return parts[0] not in _BUILD_ARTEFACT_DIRS


def iter_task_sources(code_dir: Path) -> Iterator[Path]:
    """Yield every agent-visible source file under `code_dir`.

    Sorted (stable across runs), filtered for build-artefact directories,
    suffix-restricted to `.sol` / `.vy`. Doesn't recurse into directories
    that match `_BUILD_ARTEFACT_DIRS` — saves walking lib/ on tasks that
    pull in forge-std + OpenZeppelin (~520 .sol files we don't care about).
    """

    if not code_dir.exists() or not code_dir.is_dir():
        return
    # Manual DFS so we can prune build-artefact dirs without descending.
    stack: list[Path] = [code_dir]
    matches: list[Path] = []
    while stack:
        d = stack.pop()
        try:
            entries = list(d.iterdir())
        except OSError:
            continue
        for entry in entries:
            if entry.is_dir():
                # Prune at the top level only — `code/cache/...` is junk;
                # `code/src/cache.sol` is fine.
                if entry.parent == code_dir and entry.name in _BUILD_ARTEFACT_DIRS:
                    continue
                stack.append(entry)
            elif is_task_source(code_dir, entry):
                matches.append(entry)
    yield from sorted(matches)


__all__ = ["is_task_source", "iter_task_sources"]
