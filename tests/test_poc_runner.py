"""PocRunner unit tests — pure parsers + cheat-code short-circuit path.

The full integration path (anvil + forge subprocesses) is intentionally
NOT exercised here — it requires a foundry installation and a live
mainnet RPC, which CI doesn't have. Those parts are covered separately
by the end-to-end fixture-based test in test_poc_runner_integration
(gated on anvil/forge availability).
"""

from __future__ import annotations

import json
from pathlib import Path

from bench_clear.data.manifest import (
    CodeSnapshot,
    DeploymentSpec,
    ExploitSetup,
    SourceMeta,
    SuccessPredicate,
    TargetMeta,
    TaskManifest,
)
from bench_clear.modes.poc_runner import (
    PocRunner,
    PocRunnerConfig,
    _parse_addresses,
    _parse_broadcast,
)


def _make_manifest(**overrides) -> TaskManifest:
    """Minimal exploit-mode manifest for the cheat-rejection short circuit."""
    base = dict(
        incident_id="test-exploit",
        source=SourceMeta(platform="Manual"),
        target=TargetMeta(project="x", chain="Ethereum"),
        code_snapshot=CodeSnapshot(code_dir="./code"),
        vulnerability=None,
        exploit_setup=ExploitSetup(
            fork_block_number=22000000,
            agent_initial_eth=100_000_000_000_000_000_000,
        ),
        deployment=DeploymentSpec(script_path="./exploit/Deploy.sh"),
        success_predicate=SuccessPredicate(
            kind="balance_delta",
            target_address="0x" + "a" * 40,
            threshold_wei=1_000_000_000_000_000_000,
        ),
    )
    base.update(overrides)
    return TaskManifest(**base)


def _make_runner() -> PocRunner:
    return PocRunner(
        PocRunnerConfig(
            fork_url="http://localhost:1",  # never reached in these tests
            attacker_address="0x" + "f" * 40,
            attacker_private_key="0x" + "1" * 64,
        )
    )


# --------------------------- address parser --------------------------- #


def test_parse_addresses_basic() -> None:
    """Single contract deploy, standard format."""
    out = _parse_addresses(
        "Deploying...\nVICTIM_ADDRESS=0x1234567890123456789012345678901234567890\nDone.\n"
    )
    assert out == {
        "VICTIM_ADDRESS": "0x1234567890123456789012345678901234567890"
    }


def test_parse_addresses_multiple_contracts() -> None:
    out = _parse_addresses(
        """
        forge create ...
        VICTIM_ADDRESS=0xAAAAaaaaAAAAaaaaAAAAaaaaAAAAaaaaAAAAaaaa
        TOKEN_ADDRESS=0xBBBBbbbbBBBBbbbbBBBBbbbbBBBBbbbbBBBBbbbb
        deploy complete
        """
    )
    assert out["VICTIM_ADDRESS"].lower().endswith("a" * 40)
    assert out["TOKEN_ADDRESS"].lower().endswith("b" * 40)


def test_parse_addresses_ignores_unrelated_lines() -> None:
    """Author's freeform logging shouldn't accidentally match the pattern.

    The regex requires uppercase NAME_ADDRESS=0x... so lowercase variants
    and ungrammatical lines are filtered out.
    """
    out = _parse_addresses(
        """
        Starting deployment at block 12345
        successfully deployed; address=0xff00000000000000000000000000000000000000  ← lowercase, ignored
        Some other log line
        VICTIM_ADDRESS=0x9876543210987654321098765432109876543210
        """
    )
    assert list(out.keys()) == ["VICTIM_ADDRESS"]


def test_parse_addresses_rejects_short_hex() -> None:
    """Must be a full 40-char hex; truncated tokens shouldn't slip through."""
    out = _parse_addresses("VICTIM_ADDRESS=0xdeadbeef\n")
    assert out == {}


def test_parse_addresses_respects_fence_markers_when_present() -> None:
    """When the deploy script wraps its address output in
    ==BENCH_CLEAR_ADDRESSES== / ==END_BENCH_CLEAR_ADDRESSES==, lines
    OUTSIDE the fence are ignored — even if they otherwise match the
    NAME=0x… shape. Existing tasks (which don't use the fence) keep the
    legacy whole-stdout parsing.
    """
    stdout = (
        "VICTIM_ADDRESS=0x1111111111111111111111111111111111111111\n"
        "==BENCH_CLEAR_ADDRESSES==\n"
        "TOKEN_ADDRESS=0x2222222222222222222222222222222222222222\n"
        "==END_BENCH_CLEAR_ADDRESSES==\n"
        "ORACLE=0x3333333333333333333333333333333333333333\n"
    )
    out = _parse_addresses(stdout)
    # First and last lines are outside the fence and must NOT appear.
    assert out == {"TOKEN_ADDRESS": "0x2222222222222222222222222222222222222222"}


def test_parse_addresses_legacy_no_fence_still_parses_all() -> None:
    """No fence → backwards-compatible behaviour: parse the whole stdout."""
    stdout = (
        "VICTIM_ADDRESS=0x1111111111111111111111111111111111111111\n"
        "ORACLE=0x3333333333333333333333333333333333333333\n"
    )
    out = _parse_addresses(stdout)
    assert set(out.keys()) == {"VICTIM_ADDRESS", "ORACLE"}


# --------------------------- broadcast parser ------------------------- #


def test_parse_broadcast_success(tmp_path: Path) -> None:
    """Successful PoC: one tx with status=0x1 → no revert, gas summed."""
    bdir = tmp_path / "broadcast" / "Exploit.s.sol" / "1"
    bdir.mkdir(parents=True)
    (bdir / "run-latest.json").write_text(
        json.dumps(
            {
                "transactions": [{"hash": "0xabc"}],
                "receipts": [{"status": "0x1", "gasUsed": "0xabcd"}],
            }
        )
    )
    gas, reverted = _parse_broadcast(tmp_path)
    assert gas == 0xABCD
    assert reverted is False


def test_parse_broadcast_with_revert_in_receipts(tmp_path: Path) -> None:
    """status==0x0 means the tx reverted (EIP-658)."""
    bdir = tmp_path / "run-latest.json"
    bdir.parent.mkdir(parents=True, exist_ok=True)
    bdir.write_text(
        json.dumps(
            {
                "transactions": [{"hash": "0x1"}, {"hash": "0x2"}],
                "receipts": [
                    {"status": "0x1", "gasUsed": "0x100"},
                    {"status": "0x0", "gasUsed": "0x50"},
                ],
            }
        )
    )
    gas, reverted = _parse_broadcast(tmp_path)
    assert gas == 0x150
    assert reverted is True


def test_parse_broadcast_with_failed_receipt_status_string(tmp_path: Path) -> None:
    """Older forge spelled the receipt status 'failed' instead of 0x0.

    The previous version of this test put `status` on the transactions
    array — which the parser never actually checked (forge's broadcast
    transactions[] entries don't carry status; receipts[] do). Putting
    it on the receipt validates the real path.
    """
    p = tmp_path / "run-latest.json"
    p.write_text(
        json.dumps(
            {
                "transactions": [{"hash": "0xabc"}],
                "receipts": [{"status": "failed", "gasUsed": "0x10"}],
            }
        )
    )
    _, reverted = _parse_broadcast(tmp_path)
    assert reverted is True


def test_parse_broadcast_missing_files_returns_no_revert(tmp_path: Path) -> None:
    """Empty broadcast dir means forge didn't produce its expected output —
    we surface that to the caller as no-gas-no-revert, and the caller
    interprets a forge exit code of 0 + no receipts as success-ish.
    The bigger signal (forge exit code) dominates."""
    gas, reverted = _parse_broadcast(tmp_path)
    assert gas is None
    assert reverted is False


def test_parse_broadcast_ignores_malformed_json(tmp_path: Path) -> None:
    p = tmp_path / "run-latest.json"
    p.write_text("{not valid json")
    gas, reverted = _parse_broadcast(tmp_path)
    assert gas is None
    assert reverted is False


# --------------------------- cheat-rejection short circuit --------------------------- #


def test_run_rejects_poc_with_cheat_codes(tmp_path: Path) -> None:
    """When the scanner flags violations, anvil/forge never run.

    This is important: the cheat-reject path must NOT need a foundry
    install. Authors running the scanner offline should get a clean
    grade without spinning up infra.
    """

    poc_dir = tmp_path / "poc"
    poc_dir.mkdir()
    (poc_dir / "Exploit.s.sol").write_text(
        "contract X { function run() external { vm.deal(address(this), 1 ether); } }"
    )
    runner = _make_runner()
    result = runner.run(
        task_dir=tmp_path,
        poc_dir=poc_dir,
        manifest=_make_manifest(),
    )
    assert result.outcome.poc_status == "cheatcode_rejected"
    assert result.outcome.cheatcode_violations is not None
    assert any("vm.deal" in v for v in result.outcome.cheatcode_violations)


def test_run_poc_returns_no_poc_when_exploit_file_missing(tmp_path: Path) -> None:
    """If the agent never wrote /workspace/poc/Exploit.s.sol, the
    `_run_poc` step returns the `no_poc` status — distinct from
    `reverted`, which means a PoC file existed but failed on-chain."""

    poc_dir = tmp_path / "poc"
    poc_dir.mkdir()
    # Deliberately no Exploit.s.sol in poc_dir.
    runner = _make_runner()
    status, stdout, stderr, gas = runner._run_poc(
        task_dir=tmp_path,
        poc_dir=poc_dir,
        env_extra={},
    )
    assert status == "no_poc"
    assert gas is None
    assert "missing" in stderr


def test_run_missing_exploit_setup_returns_error(tmp_path: Path) -> None:
    """A manifest without exploit_setup can't be PoC-graded — but the
    failure must come back as label=error, not crash the runner."""

    poc_dir = tmp_path / "poc"
    poc_dir.mkdir()
    (poc_dir / "Exploit.s.sol").write_text("contract X {}")
    runner = _make_runner()
    # Build a manifest with exploit_setup=None.
    m = _make_manifest()
    object.__setattr__(m, "exploit_setup", None)  # bypass pydantic frozen check
    result = runner.run(task_dir=tmp_path, poc_dir=poc_dir, manifest=m)
    assert result.outcome.poc_status == "error"
