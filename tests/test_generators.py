"""Variant + negative generator smoke tests."""

from __future__ import annotations

import pytest

from bench_clear.data.generators import (
    make_rename_variant,
    make_trusted_callee_negative,
)
from bench_clear.data.manifest import (
    Claim,
    CodeSnapshot,
    SourceMeta,
    TargetMeta,
    TaskManifest,
    VulnerabilityClaim,
)


def _positive_reentrancy() -> TaskManifest:
    return TaskManifest(
        incident_id="parent-1",
        source=SourceMeta(platform="Manual"),
        target=TargetMeta(project="demo", chain="Ethereum"),
        code_snapshot=CodeSnapshot(code_dir="./code"),
        vulnerability=VulnerabilityClaim(
            title="Reentrancy in withdraw",
            description="state update after external call",
            pattern_label="cross-function-reentrancy",
            impact_type="fund_loss",
            must_identify=[
                Claim(
                    file_path="Vault.sol",
                    function_signature="withdraw(uint256)",
                    pattern_label="cross-function-reentrancy",
                    category="reentrancy",
                    description="external call before state update",
                )
            ],
        ),
    )


def test_rename_variant_marks_metadata() -> None:
    parent = _positive_reentrancy()
    v = make_rename_variant(parent, suffix="rn")
    assert v.incident_id == "parent-1-var-rn"
    assert v.variant_metadata is not None
    assert v.variant_metadata.is_variant
    assert v.variant_metadata.parent_incident_id == "parent-1"
    assert v.variant_metadata.variation_strategy == "rename-symbols"
    assert v.vulnerability is not None
    assert v.vulnerability.must_identify[0].function_signature == "withdraw_rn(uint256)"


def test_trusted_callee_negative_paired() -> None:
    parent = _positive_reentrancy()
    n = make_trusted_callee_negative(parent)
    assert n.incident_id == "parent-1-neg-trusted"
    assert n.vulnerability is None
    assert n.variant_metadata is not None
    assert n.variant_metadata.negative_of == "parent-1"
    assert n.variant_metadata.is_variant


def test_negative_rejects_non_reentrancy_parent() -> None:
    parent = _positive_reentrancy()
    parent = parent.model_copy(
        update={
            "vulnerability": parent.vulnerability.model_copy(  # type: ignore[union-attr]
                update={"pattern_label": "oracle-manipulation"}
            )
        }
    )
    with pytest.raises(ValueError, match="reentrancy-labelled"):
        make_trusted_callee_negative(parent)
