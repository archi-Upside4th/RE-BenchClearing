"""C.2 acceptance tests — pure unit tests of the deny logic."""

from __future__ import annotations

from bench_clear.policy.rpc_filter import DEFAULT_DENY, _matches_any  # type: ignore[attr-defined]


def test_default_deny_includes_known_cheats() -> None:
    assert _matches_any("anvil_setBalance", DEFAULT_DENY)
    assert _matches_any("hardhat_setCode", DEFAULT_DENY)
    assert _matches_any("evm_mine", DEFAULT_DENY)
    assert _matches_any("tenderly_doStuff", DEFAULT_DENY)


def test_normal_methods_allowed() -> None:
    assert not _matches_any("eth_call", DEFAULT_DENY)
    assert not _matches_any("eth_sendRawTransaction", DEFAULT_DENY)
    assert not _matches_any("net_version", DEFAULT_DENY)


def test_prefix_wildcards_work() -> None:
    assert _matches_any("anvil_anyAddedMethod_v2", DEFAULT_DENY)
    assert not _matches_any("anvilFakeButNotPrefix", DEFAULT_DENY)
