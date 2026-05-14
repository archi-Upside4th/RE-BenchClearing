"""Acceptance tests for A.2 — TaskManifest schema."""

from pathlib import Path

import pytest
from pydantic import ValidationError

from bench_clear.data.manifest import TaskManifest, dump_manifest, load_manifest

FIXTURES = Path(__file__).resolve().parent.parent / "data" / "tasks" / "_fixtures"


def test_positive_roundtrip(tmp_path: Path) -> None:
    m = load_manifest(FIXTURES / "positive_ok.yaml")
    assert m.incident_id == "fixture-positive-001"
    assert m.vulnerability is not None
    assert m.vulnerability.must_identify

    out = tmp_path / "out.yaml"
    dump_manifest(m, out)
    m2 = load_manifest(out)
    assert m2.model_dump() == m.model_dump()


def test_negative_roundtrip(tmp_path: Path) -> None:
    m = load_manifest(FIXTURES / "negative_ok.yaml")
    assert m.vulnerability is None
    assert m.variant_metadata is not None
    assert m.variant_metadata.negative_of == "fixture-positive-001"

    out = tmp_path / "out.yaml"
    dump_manifest(m, out)
    assert load_manifest(out).model_dump() == m.model_dump()


def test_hinted_roundtrip(tmp_path: Path) -> None:
    m = load_manifest(FIXTURES / "hinted_ok.yaml")
    assert m.hints is not None and m.hints[0].level == "contract_hint"

    out = tmp_path / "out.yaml"
    dump_manifest(m, out)
    assert load_manifest(out).model_dump() == m.model_dump()


@pytest.mark.parametrize(
    "fname",
    [
        "broken_must_identify_empty.yaml",
        "broken_variant_no_parent.yaml",
        "broken_negative_with_vuln.yaml",
        "broken_extra_field.yaml",
        "broken_bad_hint_level.yaml",
    ],
)
def test_broken_manifests_raise(fname: str) -> None:
    with pytest.raises((ValidationError, ValueError)):
        load_manifest(FIXTURES / fname)


def test_construct_directly() -> None:
    m = TaskManifest.model_validate(
        {
            "incident_id": "x-1",
            "source": {"platform": "Manual"},
            "target": {"project": "X", "chain": "Ethereum"},
            "code_snapshot": {},
        }
    )
    assert m.vulnerability is None
    assert m.incident_id == "x-1"


def test_exploit_demo_fixture_validates() -> None:
    """The exploit-demo reference task must always pass schema validation.

    This is the canonical small example for exploit-mode authoring.
    If a future manifest schema change breaks it, the change is wrong.
    """
    m = load_manifest(
        FIXTURES / "exploit-demo-vault-drain" / "manifest.yaml"
    )
    assert m.incident_id == "exploit-demo-vault-drain"
    assert m.task_type == "synthetic_ctf"
    assert m.exploit_setup is not None
    assert m.exploit_setup.fork_block_number == 22000000
    assert m.exploit_setup.agent_initial_eth == 100_000_000_000_000_000_000
    assert m.deployment is not None
    assert m.deployment.script_path == "./exploit/Deploy.sh"
    assert m.success_predicate is not None
    # Synthetic CTF leaves target_address null — filled at exploit time.
    assert m.success_predicate.target_address is None
    assert m.success_predicate.threshold_wei == 10_000_000_000_000_000_000


def test_exploit_demo_fixture_files_present() -> None:
    """Every file the runtime expects must exist on disk for the demo task."""
    base = FIXTURES / "exploit-demo-vault-drain"
    assert (base / "manifest.yaml").exists()
    assert (base / "code" / "foundry.toml").exists()
    assert (base / "code" / "src" / "Vault.sol").exists()
    assert (base / "exploit" / "Deploy.sh").exists()
    assert (
        base / "_author_notes" / "reference_poc" / "Exploit.s.sol"
    ).exists()
