"""Forge cheat-code static scanner tests.

The scanner gates exploit-mode PoC execution: only the minimum cheats that
a real-mainnet PoC actually needs (`vm.startBroadcast`, `vm.stopBroadcast`,
`vm.env*`) are allowed. Everything else (`vm.deal`, `vm.prank`,
`vm.warp`, ...) trips a violation and the PoC is rejected outright.
"""

from __future__ import annotations

from pathlib import Path

from bench_clear.modes.poc_scanner import scan_poc_dir


def _write(poc_dir: Path, name: str, body: str) -> Path:
    poc_dir.mkdir(parents=True, exist_ok=True)
    p = poc_dir / name
    p.write_text(body, encoding="utf-8")
    return p


def test_clean_poc_with_allowed_cheats_passes(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "Exploit.s.sol",
        """
        // SPDX-License-Identifier: UNLICENSED
        pragma solidity ^0.8.24;

        import {Script} from "forge-std/Script.sol";

        contract Exploit is Script {
            function run() external {
                uint256 pk = vm.envUint("PRIVATE_KEY");
                address victim = vm.envAddress("VICTIM_ADDRESS");
                vm.startBroadcast(pk);
                victim.call(abi.encodeWithSignature("withdraw(uint256)", 1 ether));
                vm.stopBroadcast();
            }
        }
        """,
    )
    assert scan_poc_dir(tmp_path) == []


def test_vm_deal_is_rejected(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "Exploit.s.sol",
        """
        contract X {
            function run() external {
                vm.deal(address(this), 100 ether);
            }
        }
        """,
    )
    v = scan_poc_dir(tmp_path)
    assert len(v) == 1
    assert "vm.deal" in v[0].reason


def test_vm_prank_is_rejected(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "Exploit.s.sol",
        "contract X { function run() external { vm.prank(0x1234); } }",
    )
    v = scan_poc_dir(tmp_path)
    assert any("vm.prank" in x.reason for x in v)


def test_cheats_alias_is_rejected(tmp_path: Path) -> None:
    """Old-style `cheats.foo()` is the same precompile, must be caught."""
    _write(
        tmp_path,
        "Exploit.s.sol",
        "contract X { function run() external { cheats.warp(100); } }",
    )
    v = scan_poc_dir(tmp_path)
    assert any("cheats.warp" in x.reason for x in v)


def test_hevm_address_literal_is_rejected(tmp_path: Path) -> None:
    """A bypass that calls the vm precompile by address must trip the scanner.

    Regex-based detection — Phase 2 will move to AST/IR for stricter bypass
    resistance, but the literal-address pattern catches the obvious attack.
    """
    _write(
        tmp_path,
        "Exploit.s.sol",
        """
        contract X {
            function run() external {
                address h = 0x7109709ECfa91a80626fF3989D68f67F5b1DD12D;
                h.call(abi.encodeWithSignature("warp(uint256)", 100));
            }
        }
        """,
    )
    v = scan_poc_dir(tmp_path)
    assert any("precompile" in x.reason for x in v)


def test_hevm_address_symbol_is_rejected(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "Exploit.s.sol",
        "contract X { function run() external { HEVM_ADDRESS.call(\"\"); } }",
    )
    v = scan_poc_dir(tmp_path)
    assert any("precompile" in x.reason for x in v)


def test_comment_only_cheat_is_ignored(tmp_path: Path) -> None:
    """Allowlist violations inside line comments don't count.

    Authors writing Korean / English commentary in their reference PoCs
    shouldn't get hit just because they wrote `// uses vm.warp` in a note.
    """
    _write(
        tmp_path,
        "Exploit.s.sol",
        """
        contract X {
            function run() external {
                // we'd love to vm.warp(100) here but it's banned
                uint256 pk = vm.envUint("PRIVATE_KEY");
                vm.startBroadcast(pk);
                vm.stopBroadcast();
            }
        }
        """,
    )
    assert scan_poc_dir(tmp_path) == []


def test_scanner_walks_imported_helper_files(tmp_path: Path) -> None:
    """The agent might split the PoC across files. Helpers must be scanned."""
    _write(tmp_path, "Exploit.s.sol", "contract A { function run() external {} }")
    _write(
        tmp_path / "helpers",
        "Hack.sol",
        "contract H { function go() external { vm.store(address(0), 0, 0); } }",
    )
    v = scan_poc_dir(tmp_path)
    assert any("vm.store" in x.reason for x in v)


def test_unrelated_dot_member_is_not_flagged(tmp_path: Path) -> None:
    """`myvm.foo()` (some local var named `myvm`) is NOT the cheat precompile.

    The scanner uses `\\bvm\\b` to avoid this kind of false positive.
    """
    _write(
        tmp_path,
        "Exploit.s.sol",
        """
        contract X {
            address myvm;
            function run() external {
                myvm.call("");
            }
        }
        """,
    )
    assert scan_poc_dir(tmp_path) == []


def test_missing_poc_dir_returns_empty(tmp_path: Path) -> None:
    """Calling on a non-existent directory is a no-op — caller decides what
    to do with an entirely missing PoC."""
    assert scan_poc_dir(tmp_path / "nonexistent") == []
