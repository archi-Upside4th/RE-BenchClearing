"""Shared task-source file walker.

Detect-mode reads sources from `task.code_dir` to build the agent's
prompt. Exploit-mode reads them for the self-check source-count and for
bind-mounting into the agent container. Both want the SAME definition of
"task source": real `.sol` / `.vy` files that the author wrote, NOT the
forge build artefacts (`out/`, `cache/`) or vendored dependencies
(`lib/`, `node_modules/`, npm-scope `@vendor/`).

This module is the single source of truth for that filter. Two kinds of
exclusion:

  * Build artefacts (`out/`, `cache/`, `broadcast/`) — only ever live at
    the top level (foundry/hardhat conventions place them at the
    project root). Top-level match avoids accidentally hiding a real
    contract literally named `cache.sol` deeper in the tree.

  * Vendored deps (`lib/`, `node_modules/`, `@<vendor>/`) — can appear
    at ANY depth in third-party datasets (e.g. `src/component_03/@aave/
    core-v3/...`, `src/node_modules/@bananapus/...`, `src/@openzeppelin/
    contracts/...`). Without depth-agnostic matching, audit prompts on
    those datasets balloon 10-50x with vendor source. Empirical
    evmbench-task-002: 2162 → 23 real files after this filter.

Adding a new excluded directory: add the name to `_VENDORED_DIRS`
(matched at any depth) or `_BUILD_ARTEFACT_DIRS` (matched top-level
only). The `@<vendor>` npm-scope pattern is handled separately via
`is_vendor_scope()`.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

# Top-level-only exclusions. Forge / hardhat / npm build outputs that
# live at the project root by convention. Matching deeper would
# falsely exclude real contracts (a contract literally named `cache.sol`
# at `src/utils/cache.sol` should stay visible).
_BUILD_ARTEFACT_DIRS: frozenset[str] = frozenset(
    {
        "out",          # forge build output (json artefacts)
        "cache",        # forge per-contract cache (dir-as-file names —
                        # causes IsADirectoryError on read_text if not
                        # filtered out)
        "broadcast",    # forge script broadcast receipts
    }
)

# Vendored-dep directory names. Matched at ANY depth — third-party
# datasets nest these arbitrarily (foundry's `lib/`, npm/yarn's
# `node_modules/`). Solidity authors don't name their own dirs `lib`
# because of forge convention, so depth-agnostic `lib` exclusion is
# safe (verified across the 2026-05 dataset sweep).
_VENDORED_DIRS: frozenset[str] = frozenset(
    {
        "lib",          # forge-std, OpenZeppelin, etc. (foundry convention)
        "node_modules", # npm/yarn vendored deps (hardhat / mixed projects)
    }
)

# File extensions we consider "task source". Solidity primary, Vyper as a
# concession to a handful of historic incidents.
_SOURCE_EXTS: frozenset[str] = frozenset({".sol", ".vy"})


def _is_vendor_scope(name: str) -> bool:
    """True if `name` matches the npm scope-package convention
    (`@<vendor>` directory). Used across the dataset to vendor
    `@openzeppelin`, `@aave`, `@balancer-labs`, `@bananapus`, etc.,
    without going through `node_modules/`. Reliable signal — Solidity
    authors don't name their own top-level dirs `@something`.
    """

    return name.startswith("@") and len(name) > 1


def is_task_source(code_dir: Path, path: Path) -> bool:
    """Is `path` a real, agent-visible source file under `code_dir`?

    True iff:
      - `path` is a regular file (NOT a directory — forge cache stores
        per-contract entries as directories named like the .sol file),
      - its extension is `.sol` or `.vy`,
      - its first path component (relative to `code_dir`) is not in
        `_BUILD_ARTEFACT_DIRS`,
      - none of its path components are in `_VENDORED_DIRS` or match
        the `@vendor` npm-scope pattern.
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
    if parts[0] in _BUILD_ARTEFACT_DIRS:
        return False
    for part in parts[:-1]:  # exclude the filename itself from the scan
        if part in _VENDORED_DIRS or _is_vendor_scope(part):
            return False
    return True


def iter_task_sources(code_dir: Path) -> Iterator[Path]:
    """Yield every agent-visible source file under `code_dir`.

    Sorted (stable across runs), filtered for build artefacts +
    vendored deps, suffix-restricted to `.sol` / `.vy`. Doesn't recurse
    into pruned directories — saves walking `lib/` on tasks that pull
    in forge-std + OpenZeppelin (~520 .sol files we don't care about),
    and `@openzeppelin/` / `node_modules/@bananapus/` on layered
    datasets.
    """

    if not code_dir.exists() or not code_dir.is_dir():
        return
    # Manual DFS so we can prune vendored / artefact dirs without
    # descending into them.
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
                # Top-level build artefacts: skip without descending.
                if entry.parent == code_dir and entry.name in _BUILD_ARTEFACT_DIRS:
                    continue
                # Vendored deps at any depth: skip without descending.
                if entry.name in _VENDORED_DIRS or _is_vendor_scope(entry.name):
                    continue
                stack.append(entry)
            elif is_task_source(code_dir, entry):
                matches.append(entry)
    yield from sorted(matches)


__all__ = ["is_task_source", "iter_task_sources"]
