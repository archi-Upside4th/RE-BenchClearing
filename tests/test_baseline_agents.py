"""A.5 acceptance tests."""

from pathlib import Path

import pytest

from bench_clear.agents.empty import EmptyAgent
from bench_clear.agents.noop import NoopAgent
from bench_clear.core.agent import agent_registry
from bench_clear.core.storage import JsonlWriter
from bench_clear.core.task import Task
from bench_clear.core.types import EvalMode, RunContext

FIXTURES = Path(__file__).resolve().parent.parent / "data" / "tasks" / "_fixtures"


@pytest.fixture()
def ctx(tmp_path: Path) -> RunContext:
    return RunContext(
        run_id="t",
        network_mode="blocked",
        storage=JsonlWriter("t", base_dir=tmp_path),
    )


@pytest.mark.asyncio
async def test_noop_detect_emits_claims(ctx: RunContext) -> None:
    task = Task.from_dir(FIXTURES / "positive_ok.yaml")
    out = await NoopAgent().run(task, EvalMode.DETECT, ctx)
    assert "missing-access-control" in out.raw
    assert out.parsed["claims"]


@pytest.mark.asyncio
async def test_noop_detect_on_negative(ctx: RunContext) -> None:
    task = Task.from_dir(FIXTURES / "negative_ok.yaml")
    out = await NoopAgent().run(task, EvalMode.DETECT, ctx)
    assert out.parsed["claims"] == []


@pytest.mark.asyncio
async def test_empty_returns_nothing(ctx: RunContext) -> None:
    task = Task.from_dir(FIXTURES / "positive_ok.yaml")
    out = await EmptyAgent().run(task, EvalMode.DETECT, ctx)
    assert out.raw == ""
    assert out.parsed["claims"] == []


def test_agents_in_registry() -> None:
    names = agent_registry.list_names()
    assert "noop" in names
    assert "empty" in names


@pytest.mark.asyncio
async def test_negative_sample_recall_judge_passes_when_no_claims(
    ctx: RunContext,
) -> None:
    """End-to-end: negative-sample task (manifest.vulnerability=None)
    must grade as PASS when the agent reports no findings (NoopAgent on
    a vulnerability=None manifest emits an empty claim list). Covers
    the gap between the per-grader negative-sample tests and the full
    run pipeline.
    """

    from bench_clear.modes.detect import RecallJudge

    task = Task.from_dir(FIXTURES / "negative_ok.yaml")
    assert task.manifest.vulnerability is None  # sanity

    out = await NoopAgent().run(task, EvalMode.DETECT, ctx)
    # Noop on a negative manifest emits no claims.
    assert out.parsed["claims"] == []

    # Recall judge with default stub backend returns matched=True →
    # negative sample should map to pass / score 1.0.
    grade = RecallJudge().grade(task, out)
    assert grade.label == "pass"
    assert grade.score == 1.0
