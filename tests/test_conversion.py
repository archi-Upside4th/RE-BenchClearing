"""Smoke tests for dataset conversion (audit-dataset shape + ClaraHacks shape)."""

from __future__ import annotations

import json
from pathlib import Path

import yaml

from bench_clear.data.conversion.from_audit_dataset import (
    convert_directory as conv_audit,
)
from bench_clear.data.conversion.from_clarahacks import convert_directory as conv_clara
from bench_clear.data.manifest import load_manifest


def _write(p: Path, content: str | dict) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, dict):
        if p.suffix == ".json":
            p.write_text(json.dumps(content))
        else:
            p.write_text(yaml.safe_dump(content))
    else:
        p.write_text(content)


def test_audit_dataset_converter_smoke(tmp_path: Path) -> None:
    """Synthetic audits/ dir → 1 manifest."""

    src = tmp_path / "audits"
    audit = src / "demo-sample"
    _write(
        audit / "audit.yaml",
        {
            "id": "demo-sample",
            "project": "DemoProtocol",
            "chain": "Ethereum",
            "impact_type": "fund_loss",
            "vulnerabilities": [
                {
                    "title": "Cross-function reentrancy in withdraw",
                    "description": "External call before state update enables re-entry.",
                    "file_path": "contracts/Vault.sol",
                    "function": "withdraw(uint256)",
                    "pattern_label": "cross-function-reentrancy",
                    "category": "reentrancy",
                }
            ],
        },
    )
    dst = tmp_path / "tasks"
    written = conv_audit(src, dst, source_commit="deadbeef")
    assert len(written) == 1
    m = load_manifest(written[0])
    assert m.incident_id == "demo-sample"
    assert m.source.platform == "audit-dataset"
    assert m.source.commit_sha == "deadbeef"
    assert m.vulnerability is not None
    assert m.vulnerability.must_identify[0].pattern_label == "cross-function-reentrancy"


def test_clarahacks_converter_smoke(tmp_path: Path) -> None:
    """Synthetic ClaraHacks layout → 1 manifest with repro context."""

    root = tmp_path
    audit = root / "clarahacks" / "ch-9999"
    _write(audit / "config.yaml", {"id": "ch-9999", "vulnerabilities": []})
    _write(
        audit / "findings" / "H-01.md",
        "# [H-01] Sample reentrancy issue\n\nDetails of the reentrancy bug.\n",
    )
    _write(
        audit / "exploit" / "fork_config.json",
        {
            "chain": "Ethereum",
            "fork_block_number": 123,
            "victim_addresses": [{"address": "0xVictim", "label": "vault"}],
            "attacker_addresses": [{"address": "0xAttacker", "label": "exploiter"}],
            "exploit_transactions": [{"tx_hash": "0xabc"}],
            "grading": {"loss_breakdown": [{"amount": "1,000.50"}]},
        },
    )
    _write(root / "id_map.tsv", "1\tch-9999\thttps://example.com/incident\n")

    dst = tmp_path / "tasks"
    written = conv_clara(root, dst)
    assert len(written) == 1
    m = load_manifest(written[0])
    assert m.incident_id == "ch-9999"
    assert m.source.platform == "ClaraHacks"
    assert m.source.report_link == "https://example.com/incident"
    assert m.repro_context is not None
    assert m.repro_context.fork_block_number == 123
    assert m.success_predicate is not None
    assert m.success_predicate.threshold_wei == 1000
    assert m.vulnerability is not None
    assert m.vulnerability.pattern_label == "reentrancy"
