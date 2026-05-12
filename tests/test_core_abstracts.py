"""A.3 acceptance tests."""

from pathlib import Path

import pytest

from secbench.core.agent import AgentAdapter, agent_registry
from secbench.core.grader import Grader, grader_registry
from secbench.core.storage import JsonlWriter
from secbench.core.task import Task
from secbench.core.types import AgentOutput, EvalMode, GradeResult, RunContext, UnsupportedModeError

FIXTURES = Path(__file__).resolve().parent.parent / "data" / "tasks" / "_fixtures"


class _DummyAgent(AgentAdapter):
    name = "dummy-agent"
    supported_modes = {EvalMode.DETECT}

    async def run(self, task: Task, mode: EvalMode, ctx: RunContext) -> AgentOutput:
        self.assert_supports(mode)
        return AgentOutput(raw="ok")


class _DummyGrader(Grader):
    name = "dummy-grader"
    mode = EvalMode.DETECT

    def grade(self, task: Task, output: AgentOutput) -> GradeResult:
        return GradeResult(mode=self.mode, score=1.0, label="pass")


def test_cannot_instantiate_abc() -> None:
    with pytest.raises(TypeError):
        AgentAdapter()  # type: ignore[abstract]
    with pytest.raises(TypeError):
        Grader()  # type: ignore[abstract]


def test_registry_register_and_lookup() -> None:
    if "dummy-agent" not in agent_registry.list_names():
        agent_registry.register(_DummyAgent)
    if "dummy-grader" not in grader_registry.list_names():
        grader_registry.register(_DummyGrader)
    assert agent_registry.get("dummy-agent") is _DummyAgent
    assert grader_registry.get("dummy-grader") is _DummyGrader
    assert "dummy-agent" in agent_registry.list_names()
    assert "dummy-grader" in grader_registry.list_names()


@pytest.mark.asyncio
async def test_unsupported_mode_raises(tmp_path: Path) -> None:
    task = Task.from_dir(FIXTURES / "positive_ok.yaml")
    writer = JsonlWriter("t-1", base_dir=tmp_path)
    ctx = RunContext(run_id="t-1", network_mode="blocked", storage=writer, skills=[])
    agent = _DummyAgent()
    with pytest.raises(UnsupportedModeError):
        await agent.run(task, EvalMode.EXPLOIT, ctx)


def test_empty_skills_ok(tmp_path: Path) -> None:
    writer = JsonlWriter("t-2", base_dir=tmp_path)
    ctx = RunContext(run_id="t-2", network_mode="blocked", storage=writer, skills=[])
    assert ctx.skills == []
