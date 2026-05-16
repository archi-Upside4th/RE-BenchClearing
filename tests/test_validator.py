"""validate_dataset tests — now (errors, warnings) tuple API."""

from pathlib import Path

from bench_clear.data.validator import validate_dataset

FIXTURES = Path(__file__).resolve().parent.parent / "data" / "tasks" / "_fixtures"


def test_ok_fixtures_pass() -> None:
    errors, _warnings = validate_dataset(FIXTURES / "positive_ok.yaml")
    assert errors == []
    errors, _ = validate_dataset(FIXTURES / "negative_ok.yaml")
    assert errors == []
    errors, _ = validate_dataset(FIXTURES / "hinted_ok.yaml")
    assert errors == []


def test_broken_fixtures_fail() -> None:
    for name in [
        "broken_must_identify_empty.yaml",
        "broken_variant_no_parent.yaml",
        "broken_negative_with_vuln.yaml",
        "broken_extra_field.yaml",
        "broken_bad_hint_level.yaml",
    ]:
        errors, _ = validate_dataset(FIXTURES / name)
        assert errors, f"expected {name} to fail validation"


def test_dataset_walk_includes_fixtures_when_pointed_directly() -> None:
    """Pointing at _fixtures explicitly still picks up broken files."""

    errors, _ = validate_dataset(FIXTURES)
    bad_names = {p.name for p, _ in errors}
    assert "broken_must_identify_empty.yaml" in bad_names


def test_fixtures_excluded_when_walking_parent() -> None:
    """Walking `data/tasks` should NOT trip on `_fixtures/broken_*.yaml`.

    Regression: previously `bench-clear validate-dataset data/tasks` failed with
    5 invalid manifests because `_fixtures/broken_*.yaml` was being picked up.
    """

    tasks_root = FIXTURES.parent  # data/tasks
    errors, _ = validate_dataset(tasks_root)
    bad_names = {p.name for p, _ in errors}
    assert "broken_must_identify_empty.yaml" not in bad_names
    assert "broken_extra_field.yaml" not in bad_names


def test_code_dir_missing_is_warning_by_default(tmp_path: Path) -> None:
    """Manifest declaring code_dir but no actual files → warning, not error."""

    # Build a minimal valid manifest pointing at a non-existent code dir.
    manifest = tmp_path / "manifest.yaml"
    manifest.write_text(
        """
incident_id: code-dir-test
source: { platform: Manual }
target: { project: x, chain: Ethereum }
code_snapshot: { code_dir: ./code }
vulnerability:
  title: x
  description: x
  pattern_label: reentrancy
  impact_type: fund_loss
  must_identify:
    - file_path: src/X.sol
      function_signature: f()
      pattern_label: reentrancy
      category: reentrancy
      description: x
""".strip()
    )
    errors, warnings = validate_dataset(manifest)
    assert errors == []
    assert any("code_dir" in msg for _, msg in warnings)


def test_code_dir_missing_is_error_in_strict_mode(tmp_path: Path) -> None:
    manifest = tmp_path / "manifest.yaml"
    manifest.write_text(
        """
incident_id: code-dir-strict
source: { platform: Manual }
target: { project: x, chain: Ethereum }
code_snapshot: { code_dir: ./code }
vulnerability:
  title: x
  description: x
  pattern_label: reentrancy
  impact_type: fund_loss
  must_identify:
    - file_path: src/X.sol
      function_signature: f()
      pattern_label: reentrancy
      category: reentrancy
      description: x
""".strip()
    )
    errors, _ = validate_dataset(manifest, strict_code_dir=True)
    assert any("code_dir" in msg for _, msg in errors)


def test_leak_guard_warns_on_audit_report_inside_code_dir(tmp_path: Path) -> None:
    """A manifest whose code_dir contains a file named like an answer
    key (AUDIT_REPORT.md, GROUND_TRUTH.txt, solutions.md, …) must emit
    a warning — that file would be mounted RO to the agent and leak
    all the answers.
    """

    task_dir = tmp_path / "task"
    code_dir = task_dir / "code"
    code_dir.mkdir(parents=True)
    (code_dir / "src").mkdir()
    (code_dir / "src" / "X.sol").write_text("contract X {}", encoding="utf-8")
    # The leaky file — exactly the foot-gun we want to catch.
    (code_dir / "AUDIT_REPORT.md").write_text("# answers\n", encoding="utf-8")

    manifest = task_dir / "manifest.yaml"
    manifest.write_text(
        """
incident_id: leak-test-001
source: { platform: Manual }
target: { project: Leak Test, chain: Ethereum }
code_snapshot: { code_dir: ./code }
vulnerability:
  title: x
  description: x
  pattern_label: x
  impact_type: fund_loss
  must_identify:
    - file_path: src/X.sol
      function_signature: f()
      pattern_label: x
      category: x
      description: x
""".strip(),
        encoding="utf-8",
    )
    errors, warnings = validate_dataset(manifest)
    assert errors == []
    assert any(
        "answer-key" in msg or "AUDIT_REPORT" in msg.upper()
        for _, msg in warnings
    )
