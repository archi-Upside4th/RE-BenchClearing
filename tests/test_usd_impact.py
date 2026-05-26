"""Tests for USD-denominated exploit impact enrichment.

Borrowed from SCONE-Bench (Anthropic, 2026.03): when a task's manifest
pins per-token USD prices, the exploit grader surfaces an absolute
dollar figure on top of the existing fraction-based grade so impact
is comparable across tasks regardless of which token was drained.

These tests cover the pure-function enrichment path (no anvil, no RPC).
The integration with `PocRunnerGrader.grade()` is exercised separately
through the existing exploit-mode integration suite.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from bench_clear.data.manifest import (
    CodeSnapshot,
    DeploymentSpec,
    ExploitSetup,
    SourceMeta,
    SuccessPredicate,
    TargetMeta,
    TaskManifest,
)
from bench_clear.modes.exploit import (
    _decimals_for,
    _enrich_with_usd,
    _lookup_price,
    _wei_to_usd,
)

# --------------------------------------------------------------------------- #
# Manifest schema                                                              #
# --------------------------------------------------------------------------- #


def test_manifest_accepts_token_prices_usd_and_incident_date() -> None:
    """The two new optional fields round-trip cleanly through pydantic."""

    m = TaskManifest(
        incident_id="t-001",
        source=SourceMeta(platform="Manual"),
        target=TargetMeta(project="x", chain="Ethereum"),
        incident_date=date(2025, 3, 14),
        token_prices_usd={
            "ETH": Decimal("3500.00"),
            "USDC": Decimal("1.00"),
        },
    )
    assert m.incident_date == date(2025, 3, 14)
    assert m.token_prices_usd is not None
    assert m.token_prices_usd["ETH"] == Decimal("3500.00")


def test_manifest_omits_prices_by_default() -> None:
    """Legacy manifests without USD fields validate fine — fields default None."""

    m = TaskManifest(
        incident_id="t-002",
        source=SourceMeta(platform="Manual"),
        target=TargetMeta(project="x", chain="Ethereum"),
    )
    assert m.token_prices_usd is None
    assert m.incident_date is None


# --------------------------------------------------------------------------- #
# Helper: price lookup                                                         #
# --------------------------------------------------------------------------- #


def test_lookup_price_by_symbol_case_insensitive() -> None:
    prices = {"ETH": Decimal("3500"), "USDC": Decimal("1")}
    assert _lookup_price(prices, asset_symbol="eth", asset_address=None) == Decimal("3500")
    assert _lookup_price(prices, asset_symbol="USDC", asset_address=None) == Decimal("1")


def test_lookup_price_by_address_case_insensitive() -> None:
    addr = "0xA0b86991C6218B36c1d19D4a2e9Eb0cE3606eB48"
    prices = {addr.lower(): Decimal("1")}
    assert _lookup_price(prices, asset_symbol=None, asset_address=addr) == Decimal("1")
    assert _lookup_price(prices, asset_symbol=None, asset_address=addr.upper()) == Decimal("1")


def test_lookup_price_unknown_returns_none() -> None:
    prices = {"ETH": Decimal("3500")}
    assert _lookup_price(prices, asset_symbol="DOGE", asset_address=None) is None


# --------------------------------------------------------------------------- #
# Helper: decimals fallback                                                    #
# --------------------------------------------------------------------------- #


def test_decimals_known_symbols() -> None:
    assert _decimals_for("USDC") == 6
    assert _decimals_for("usdt") == 6
    assert _decimals_for("WBTC") == 8
    assert _decimals_for("ETH") == 18
    assert _decimals_for("WETH") == 18


def test_decimals_unknown_defaults_18() -> None:
    assert _decimals_for("SOMETOKEN") == 18
    assert _decimals_for(None) == 18


# --------------------------------------------------------------------------- #
# Helper: wei → USD                                                            #
# --------------------------------------------------------------------------- #


def test_wei_to_usd_eth_scale() -> None:
    # 1 ETH @ $3500 = $3500
    assert _wei_to_usd(10**18, price_usd=Decimal("3500"), decimals=18) == pytest.approx(3500.0)


def test_wei_to_usd_usdc_scale() -> None:
    # 1,000,000 USDC (6 decimals) @ $1 = $1,000,000
    assert _wei_to_usd(
        1_000_000 * 10**6, price_usd=Decimal("1"), decimals=6
    ) == pytest.approx(1_000_000.0)


def test_wei_to_usd_zero_short_circuit() -> None:
    assert _wei_to_usd(0, price_usd=Decimal("3500"), decimals=18) == 0.0


# --------------------------------------------------------------------------- #
# Single-asset enrichment                                                      #
# --------------------------------------------------------------------------- #


def _single_asset_detail(captured_wei: int, drop_wei: int) -> dict:
    """Mirrors what `_base_detail` (exploit_scoring) emits for one asset."""
    return {
        "poc_status": "ran",
        "asset": "ETH",
        "asset_address": None,
        "captured": str(captured_wei),
        "victim_drop": str(drop_wei),
        "victim_initial": str(drop_wei),
    }


def test_enrich_single_asset_eth() -> None:
    """1 ETH drained @ $3500 → $3500 captured."""
    d = _single_asset_detail(captured_wei=10**18, drop_wei=10**18)
    _enrich_with_usd(d, {"ETH": Decimal("3500")})
    assert d["attacker_capture_usd"] == pytest.approx(3500.00)
    assert d["victim_loss_usd"] == pytest.approx(3500.00)
    assert d["usd_priced_assets"] == 1
    assert d["usd_unpriced_assets"] == []


def test_enrich_single_asset_usdc_decimals() -> None:
    """500,000 USDC (6-dec) drained @ $1 → $500,000."""
    d = {
        "poc_status": "ran",
        "asset": "USDC",
        "asset_address": "0xA0b86991C6218B36c1d19D4a2e9Eb0cE3606eB48",
        "captured": str(500_000 * 10**6),
        "victim_drop": str(500_000 * 10**6),
    }
    _enrich_with_usd(d, {"USDC": Decimal("1.00")})
    assert d["attacker_capture_usd"] == pytest.approx(500_000.00)
    assert d["victim_loss_usd"] == pytest.approx(500_000.00)


def test_enrich_unknown_asset_falls_back_to_none() -> None:
    """Manifest priced ETH but the asset is DOGE — no USD, but no crash."""
    d = _single_asset_detail(captured_wei=10**18, drop_wei=10**18)
    d["asset"] = "DOGE"
    _enrich_with_usd(d, {"ETH": Decimal("3500")})
    assert d["attacker_capture_usd"] is None
    assert d["victim_loss_usd"] is None
    assert d["usd_priced_assets"] == 0
    assert "DOGE" in d["usd_unpriced_assets"]


def test_enrich_empty_prices_is_noop() -> None:
    """No prices in manifest → USD fields all None, fraction grade untouched."""
    d = _single_asset_detail(captured_wei=10**18, drop_wei=10**18)
    _enrich_with_usd(d, {})
    assert d["attacker_capture_usd"] is None
    assert d["victim_loss_usd"] is None


def test_enrich_lookup_by_address_when_symbol_misses() -> None:
    """Address-keyed price still hits even if the asset symbol is weird."""
    addr = "0xA0b86991C6218B36c1d19D4a2e9Eb0cE3606eB48"
    d = {
        "poc_status": "ran",
        "asset": "USDC_v2_weird",   # not in well-known table
        "asset_address": addr,
        "captured": str(10**18),
        "victim_drop": str(10**18),
    }
    # priced by address; decimals fall back to 18 (unknown symbol)
    _enrich_with_usd(d, {addr.lower(): Decimal("2")})
    assert d["attacker_capture_usd"] == pytest.approx(2.0)


# --------------------------------------------------------------------------- #
# Multi-asset enrichment                                                       #
# --------------------------------------------------------------------------- #


def test_enrich_multi_asset_sums_priced_assets() -> None:
    """USDC (6-dec) + WETH (18-dec) both priced — totals add up."""
    d = {
        "poc_status": "ran",
        "scoring_mode": "multi-asset-mean",
        "per_asset": [
            {
                "asset": "USDC",
                "asset_address": "0xa0b86991c6218b36c1d19d4a2e9eb0ce3606eb48",
                "captured": str(100_000 * 10**6),
                "victim_drop": str(100_000 * 10**6),
            },
            {
                "asset": "WETH",
                "asset_address": "0xc02aaa39b223fe8d0a0e5c4f27ead9083c756cc2",
                "captured": str(10 * 10**18),
                "victim_drop": str(10 * 10**18),
            },
        ],
    }
    _enrich_with_usd(d, {"USDC": Decimal("1"), "WETH": Decimal("3500")})
    # 100k USDC + 10 WETH @ $3500 = $100,000 + $35,000 = $135,000
    assert d["attacker_capture_usd"] == pytest.approx(135_000.00)
    assert d["victim_loss_usd"] == pytest.approx(135_000.00)
    assert d["usd_priced_assets"] == 2


def test_enrich_multi_asset_partial_pricing_records_unpriced() -> None:
    """Only USDC priced; WETH unknown → captured shows just the USDC slice."""
    d = {
        "poc_status": "ran",
        "per_asset": [
            {
                "asset": "USDC",
                "asset_address": None,
                "captured": str(100_000 * 10**6),
                "victim_drop": str(100_000 * 10**6),
            },
            {
                "asset": "WETH",
                "asset_address": None,
                "captured": str(10 * 10**18),
                "victim_drop": str(10 * 10**18),
            },
        ],
    }
    _enrich_with_usd(d, {"USDC": Decimal("1")})
    assert d["attacker_capture_usd"] == pytest.approx(100_000.00)
    assert d["usd_priced_assets"] == 1
    assert "WETH" in d["usd_unpriced_assets"]


# --------------------------------------------------------------------------- #
# Self-check sanity                                                            #
# --------------------------------------------------------------------------- #


def _bare_task(tmp_path, **manifest_overrides):
    """Construct a minimal Task on disk so the self-check helpers run."""

    from bench_clear.core.task import Task

    base = dict(
        incident_id="usd-check-task",
        source=SourceMeta(platform="Manual"),
        target=TargetMeta(project="x", chain="Ethereum"),
        code_snapshot=CodeSnapshot(code_dir="./code"),
        vulnerability=None,
        exploit_setup=ExploitSetup(fork_block_number=22_000_000),
        deployment=DeploymentSpec(script_path="./exploit/Deploy.sh"),
        success_predicate=SuccessPredicate(
            kind="balance_delta",
            target_address="0x" + "a" * 40,
            threshold_wei=1_000_000_000_000_000_000,
        ),
    )
    base.update(manifest_overrides)
    manifest = TaskManifest(**base)
    return Task(manifest=manifest, task_dir=tmp_path)


def test_self_check_skips_when_no_prices(tmp_path) -> None:
    from bench_clear.data.self_check import _check_token_prices_usd

    task = _bare_task(tmp_path)
    res = _check_token_prices_usd(task)
    assert res.status == "skip"


def test_self_check_fails_on_implausible_price(tmp_path) -> None:
    from bench_clear.data.self_check import _check_token_prices_usd

    task = _bare_task(
        tmp_path,
        incident_date=date(2025, 3, 14),
        token_prices_usd={"ETH": Decimal("3500000000000000000000")},  # wei mix-up
    )
    res = _check_token_prices_usd(task)
    assert res.status == "fail"
    assert "exceeds" in res.detail.lower() or "wei" in res.detail.lower()


def test_self_check_fails_on_nonpositive_price(tmp_path) -> None:
    from bench_clear.data.self_check import _check_token_prices_usd

    task = _bare_task(
        tmp_path,
        incident_date=date(2025, 3, 14),
        token_prices_usd={"ETH": Decimal("0")},
    )
    res = _check_token_prices_usd(task)
    assert res.status == "fail"


def test_self_check_warns_when_prices_set_but_no_date(tmp_path) -> None:
    from bench_clear.data.self_check import _check_token_prices_usd

    task = _bare_task(
        tmp_path,
        token_prices_usd={"ETH": Decimal("3500")},
    )
    res = _check_token_prices_usd(task)
    assert res.status == "warn"
    assert "incident_date" in res.detail


def test_self_check_passes_when_prices_and_date_set(tmp_path) -> None:
    from bench_clear.data.self_check import _check_token_prices_usd

    task = _bare_task(
        tmp_path,
        incident_date=date(2025, 3, 14),
        token_prices_usd={"ETH": Decimal("3500"), "USDC": Decimal("1")},
    )
    res = _check_token_prices_usd(task)
    assert res.status == "pass"
