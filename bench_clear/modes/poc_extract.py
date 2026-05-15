"""Fallback extractor: pull a forge-script PoC out of an agent's text output.

Most free-tier LLMs (gpt-oss-120b:free, qwen3-coder:free, llama-3.x:free,
deepseek :free, etc.) are weak at tool use. Given the exploit-mode
prompt that asks them to "use bash to write /workspace/poc/Exploit.s.sol",
they routinely emit the PoC inside a ```solidity fenced code block in
their final response instead of running `cat > /workspace/poc/...`. The
file on disk stays empty and PocRunner returns label=reverted with
"PoC entry Exploit.s.sol missing" — a frustrating false negative that
hides what the model actually produced.

This module bridges that gap. The harness calls `extract_poc(text)`
after the agent loop finishes; if it returns a Solidity blob, the
harness writes it to <task_dir>/poc/Exploit.s.sol before the grader
runs.

Extraction strategy (in priority order):

  1. Look for fenced code blocks tagged ```solidity / ```sol /
     ```javascript / ```js / ```` — basically any fence.
  2. Among the matches, prefer blocks containing BOTH
     `contract Exploit` and `function run()` — that's the PoC entry
     contract the grader expects.
  3. If nothing matches both, accept the longest fenced block that
     contains `function run()` — that's still likely the PoC even if
     the agent named the contract differently (the grader's
     --target-contract is "Exploit", but staging code will warn loudly
     if the entry name diverges).
  4. If still nothing, return None — the grader will report the
     existing "PoC entry missing" reverted label.
"""

from __future__ import annotations

import re

# Match either ```<tag> ... ``` or plain ``` ... ```. The (?s:...) makes
# the body dot-match newlines; .*? is lazy so we get one block per
# match. Tag is optional, captured so we can prefer Solidity tags.
_FENCE_RE = re.compile(
    r"```(?P<tag>[A-Za-z0-9_+\-.]*)\s*\n(?P<body>.*?)```",
    re.DOTALL,
)

_LANG_TAGS_PREFERRED = ("solidity", "sol", "sol-script")


def extract_poc(text: str) -> str | None:
    """Return the most likely PoC Solidity source from a free-form agent
    output, or None if no plausible block is present.
    """

    if not text:
        return None
    blocks: list[tuple[str, str]] = [
        (m.group("tag").lower(), m.group("body").strip())
        for m in _FENCE_RE.finditer(text)
    ]
    if not blocks:
        return None

    # Pass 1: prefer Solidity-tagged blocks that look like our PoC
    # (contract Exploit + function run()).
    for tag, body in blocks:
        if tag in _LANG_TAGS_PREFERRED and _is_poc_shape(body):
            return body
    # Pass 2: any tag, but must have both markers AND look like Solidity.
    for _, body in blocks:
        if _is_poc_shape(body) and _looks_like_solidity(body):
            return body
    # Pass 3: longest Solidity-tagged block with function run().
    sol_blocks = [
        b for t, b in blocks
        if t in _LANG_TAGS_PREFERRED and "function run()" in b
    ]
    if sol_blocks:
        return max(sol_blocks, key=len)
    # Pass 4: longest any-tag block with function run() — but require
    # _some_ Solidity-shaped marker (pragma / contract / interface)
    # before accepting. Without this guard a `python` or `text` fence
    # containing pseudocode like `# function run(): drain()` would be
    # written to disk, then forge would fail to compile and the PoC
    # would be labelled `reverted` instead of `no_poc`.
    any_run = [
        b for _, b in blocks
        if "function run()" in b and _looks_like_solidity(b)
    ]
    if any_run:
        return max(any_run, key=len)
    return None


def _is_poc_shape(body: str) -> bool:
    """True iff the block both names a contract called Exploit AND
    defines a `function run()` — strong signal it's the entry point
    the PocRunner grader stages as `script/Exploit.s.sol`."""

    return "contract Exploit" in body and "function run()" in body


def _looks_like_solidity(body: str) -> bool:
    """Cheap heuristic: does the block contain a pragma, contract,
    interface, or library declaration? Used to reject pseudocode
    blocks that happen to mention `function run()` in passing."""

    return any(
        marker in body
        for marker in ("pragma solidity", "contract ", "interface ", "library ")
    )


__all__ = ["extract_poc"]
