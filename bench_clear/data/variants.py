"""E.4 — Variant generation helpers.

Generates superficial variants for contamination-resistance:
- variable / function renaming
- whitespace + comment reformat
- expression rewrites (`a.transfer(b, x)` ↔ `a.call{value:x}(...)`)
"""

from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(slots=True)
class RenameMap:
    funcs: dict[str, str]
    vars: dict[str, str]


def rename_symbols(src: str, m: RenameMap) -> str:
    out = src
    for old, new in {**m.funcs, **m.vars}.items():
        out = re.sub(rf"\b{re.escape(old)}\b", new, out)
    return out


_TRANSFER_RE = re.compile(r"(\w+)\.transfer\(\s*([^,)]+)\s*\)")


def transfer_to_call(src: str) -> str:
    """Rewrite `to.transfer(x)` → `(bool ok,) = to.call{value: x}(""); require(ok);`."""

    def repl(m: re.Match[str]) -> str:
        to = m.group(1)
        amount = m.group(2)
        return (
            f'(bool _ok, ) = payable({to}).call{{value: {amount}}}(""); require(_ok, "send fail")'
        )

    return _TRANSFER_RE.sub(repl, src)


def reformat_whitespace(src: str) -> str:
    """Cheap reformat: strip trailing whitespace, collapse blank-line runs."""

    lines = [ln.rstrip() for ln in src.splitlines()]
    out: list[str] = []
    blanks = 0
    for ln in lines:
        if not ln.strip():
            blanks += 1
            if blanks > 1:
                continue
        else:
            blanks = 0
        out.append(ln)
    return "\n".join(out) + "\n"
