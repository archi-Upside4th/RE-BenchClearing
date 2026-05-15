"""Markdown-to-PoC extraction tests.

The fallback runs after the agent loop finishes when
<task_dir>/poc/Exploit.s.sol is missing — typically because a free-tier
model emitted the PoC in a fenced block instead of writing it via bash.
"""

from __future__ import annotations

from bench_clear.modes.poc_extract import extract_poc

_GOOD_POC = """\
contract Exploit is Script {
    function run() external {
        uint256 pk = vm.envUint("PRIVATE_KEY");
        vm.startBroadcast(pk);
        vm.stopBroadcast();
    }
}"""


def test_extract_from_solidity_fence() -> None:
    text = f"""
Here's my exploit:

```solidity
{_GOOD_POC}
```

DONE
"""
    assert extract_poc(text) == _GOOD_POC


def test_extract_from_sol_alias_tag() -> None:
    text = f"```sol\n{_GOOD_POC}\n```"
    assert extract_poc(text) == _GOOD_POC


def test_extract_from_untagged_fence() -> None:
    """No ```solidity tag — just plain triple-backticks. Some smaller
    free-tier models output that shape."""
    text = f"```\n{_GOOD_POC}\n```"
    assert extract_poc(text) == _GOOD_POC


def test_returns_none_on_empty_input() -> None:
    assert extract_poc("") is None
    assert extract_poc("DONE") is None


def test_returns_none_when_no_fences() -> None:
    """A long prose-only response (no code blocks) → no extraction."""
    assert extract_poc("I will exploit by calling foo. Then bar. DONE.") is None


def test_prefers_solidity_tag_over_plain_fence() -> None:
    """When multiple fenced blocks exist, the Solidity-tagged one wins
    even if a plain block also has the right shape."""
    text = f"""
First a wrong block in plain fence:
```
contract Exploit is Script {{ function run() external {{ revert("nope"); }} }}
```

Then the real one:
```solidity
{_GOOD_POC}
```
"""
    out = extract_poc(text)
    assert out is not None
    assert "revert(\"nope\")" not in out
    assert "vm.envUint(\"PRIVATE_KEY\")" in out


def test_picks_block_with_function_run_when_no_contract_exploit() -> None:
    """A model that named its contract `Attack` instead of `Exploit`
    should still be salvageable — match on `function run()`."""
    body = """\
contract Attack is Script {
    function run() external {
        // attack
    }
}"""
    text = f"```solidity\n{body}\n```"
    out = extract_poc(text)
    assert out is not None
    assert "function run()" in out


def test_picks_longest_run_block_when_multiple_present() -> None:
    """Two `function run()` blocks; the longer (real exploit) wins."""
    short = """\
contract X is Script { function run() external {} }"""
    long_body = f"""\
contract Exploit is Script {{
    function run() external {{
        {('// step;' + chr(10)) * 20}
    }}
}}"""
    text = f"```sol\n{short}\n```\n\n```sol\n{long_body}\n```"
    out = extract_poc(text)
    assert out is not None
    assert "step" in out  # the longer one


def test_strips_surrounding_whitespace() -> None:
    """Leading/trailing whitespace inside the fence is removed."""
    text = f"""```solidity

{_GOOD_POC}

```"""
    out = extract_poc(text)
    assert out is not None
    assert not out.startswith("\n")
    assert not out.endswith("\n")


def test_python_pseudocode_fence_with_function_run_is_rejected() -> None:
    """A non-Solidity block that happens to mention `function run()` (in
    a Python comment, in a Markdown bullet, etc.) must NOT be accepted.

    Without this guard, the agent emitting `# function run(): drain()`
    inside a ```python fence used to be written verbatim to
    Exploit.s.sol → forge compile failure → grade=reverted (instead of
    the more honest grade=no_poc).
    """
    text = (
        "```python\n"
        "# Algorithm:\n"
        "# function run(): drain victim then withdraw\n"
        "for tx in transactions:\n"
        "    submit(tx)\n"
        "```\n"
    )
    assert extract_poc(text) is None


def test_solidity_fence_without_pragma_or_contract_marker_is_rejected() -> None:
    """Pass-4 fallback (any-tag block with `function run()`) requires
    a Solidity-shaped marker. Bare prose with `function run()` →
    reject."""
    text = (
        "```\n"
        "Suggested approach for function run(): just call victim.drain().\n"
        "```\n"
    )
    assert extract_poc(text) is None
