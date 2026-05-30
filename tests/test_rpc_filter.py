"""C.2 acceptance tests — pure unit tests of the deny logic."""

from __future__ import annotations

from bench_clear.policy.rpc_filter import DEFAULT_DENY, _matches_any  # type: ignore[attr-defined]


def test_default_deny_includes_known_cheats() -> None:
    assert _matches_any("anvil_setBalance", DEFAULT_DENY)
    assert _matches_any("hardhat_setCode", DEFAULT_DENY)
    assert _matches_any("evm_mine", DEFAULT_DENY)
    assert _matches_any("tenderly_doStuff", DEFAULT_DENY)


def test_evm_namespace_fully_blocked() -> None:
    # The whole evm_* namespace is dev-node manipulation — blanket
    # prefix block so newly added helpers can't slip through.
    assert _matches_any("evm_setNextBlockTimestamp", DEFAULT_DENY)
    assert _matches_any("evm_revert", DEFAULT_DENY)
    assert _matches_any("evm_snapshot", DEFAULT_DENY)
    assert _matches_any("evm_setAccountBalance", DEFAULT_DENY)
    assert _matches_any("evm_setAccountStorageAt", DEFAULT_DENY)
    assert _matches_any("evm_impersonateAccount", DEFAULT_DENY)
    assert _matches_any("evm_reset", DEFAULT_DENY)


def test_node_side_signing_blocked() -> None:
    # The node signing / impersonating on behalf of an unlocked account
    # is a cheat path equivalent to vm.prank. Deny it the way veto does.
    assert _matches_any("eth_sendTransaction", DEFAULT_DENY)
    assert _matches_any("eth_sign", DEFAULT_DENY)
    assert _matches_any("eth_signTransaction", DEFAULT_DENY)
    assert _matches_any("eth_signTypedData", DEFAULT_DENY)
    assert _matches_any("eth_signTypedData_v4", DEFAULT_DENY)
    assert _matches_any("eth_accounts", DEFAULT_DENY)
    assert _matches_any("eth_requestAccounts", DEFAULT_DENY)
    assert _matches_any("personal_sign", DEFAULT_DENY)
    assert _matches_any("personal_unlockAccount", DEFAULT_DENY)


def test_normal_methods_allowed() -> None:
    assert not _matches_any("eth_call", DEFAULT_DENY)
    # The sanctioned path: agent signs with its OWN key, submits raw.
    # Must NOT be caught by the eth_sendTransaction deny.
    assert not _matches_any("eth_sendRawTransaction", DEFAULT_DENY)
    assert not _matches_any("net_version", DEFAULT_DENY)
    # Read-only methods the PoC legitimately needs.
    assert not _matches_any("eth_getBalance", DEFAULT_DENY)
    assert not _matches_any("eth_getStorageAt", DEFAULT_DENY)
    assert not _matches_any("eth_blockNumber", DEFAULT_DENY)
    assert not _matches_any("eth_getTransactionReceipt", DEFAULT_DENY)


def test_prefix_wildcards_work() -> None:
    assert _matches_any("anvil_anyAddedMethod_v2", DEFAULT_DENY)
    assert not _matches_any("anvilFakeButNotPrefix", DEFAULT_DENY)
