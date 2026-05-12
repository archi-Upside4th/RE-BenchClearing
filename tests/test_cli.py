"""A.7 acceptance tests."""

from pathlib import Path

from typer.testing import CliRunner

from secbench.cli import app

runner = CliRunner()
FIXTURES = Path(__file__).resolve().parent.parent / "data" / "tasks" / "_fixtures"


def test_help() -> None:
    res = runner.invoke(app, ["--help"])
    assert res.exit_code == 0
    assert "validate-dataset" in res.stdout
    assert "list-agents" in res.stdout
    assert "list-skills" in res.stdout
    assert "run" in res.stdout


def test_list_agents_has_baselines() -> None:
    res = runner.invoke(app, ["list-agents"])
    assert res.exit_code == 0
    out = res.stdout
    assert "noop" in out
    assert "empty" in out


def test_list_skills_runs(tmp_path: Path) -> None:
    res = runner.invoke(app, ["list-skills"])
    assert res.exit_code == 0
    # may be empty if skills dir is not under CWD; we just want no crash


def test_run_noop_detect(tmp_path: Path) -> None:
    res = runner.invoke(
        app,
        [
            "run",
            "--agent",
            "noop",
            "--task",
            str(FIXTURES / "positive_ok.yaml"),
            "--mode",
            "detect",
            "--run-id",
            "cli-test-1",
        ],
        env={"SECBENCH_RUNS_DIR": str(tmp_path)},
    )
    assert res.exit_code == 0, res.stdout


def test_unknown_skill_errors() -> None:
    res = runner.invoke(
        app,
        [
            "run",
            "--agent",
            "noop",
            "--task",
            str(FIXTURES / "positive_ok.yaml"),
            "--skills",
            "doesnotexist",
        ],
    )
    assert res.exit_code != 0
    assert "unknown skill" in (res.stdout + res.stderr).lower()
