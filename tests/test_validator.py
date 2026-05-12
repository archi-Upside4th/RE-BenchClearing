"""B.7 acceptance tests."""

from pathlib import Path

from secbench.data.validator import validate_dataset

FIXTURES = Path(__file__).resolve().parent.parent / "data" / "tasks" / "_fixtures"


def test_ok_fixtures_pass() -> None:
    bad = validate_dataset(FIXTURES / "positive_ok.yaml")
    assert bad == []
    bad = validate_dataset(FIXTURES / "negative_ok.yaml")
    assert bad == []
    bad = validate_dataset(FIXTURES / "hinted_ok.yaml")
    assert bad == []


def test_broken_fixtures_fail() -> None:
    for name in [
        "broken_must_identify_empty.yaml",
        "broken_variant_no_parent.yaml",
        "broken_negative_with_vuln.yaml",
        "broken_extra_field.yaml",
        "broken_bad_hint_level.yaml",
    ]:
        bad = validate_dataset(FIXTURES / name)
        assert bad, f"expected {name} to fail validation"


def test_dataset_walk() -> None:
    # walking the whole _fixtures dir picks up both ok and broken; broken should be reported
    bad = validate_dataset(FIXTURES)
    bad_names = {p.name for p, _ in bad}
    assert "broken_must_identify_empty.yaml" in bad_names
