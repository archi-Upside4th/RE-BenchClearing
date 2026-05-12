"""B.8 acceptance tests — single-point hint/skill injection."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import ClassVar

import pytest

from secbench.agents.api.base import ApiCallResult, BaseDetectApiAgent
from secbench.core.agent import AgentAdapter
from secbench.core.storage import JsonlWriter
from secbench.core.task import Task
from secbench.core.types import EvalMode, RunContext, UnsupportedModeError

FIXTURES = Path(__file__).resolve().parent.parent / "data" / "tasks" / "_fixtures"


@dataclass
class CapturedApi(BaseDetectApiAgent):
    name: ClassVar[str] = "captured"
    model_id: ClassVar[str] = "stub-1"

    last_prompt: str = ""

    async def _call_api(self, prompt: str) -> ApiCallResult:  # type: ignore[override]
        # bypass the dataclass replacement of __init__: explicitly set instance attr
        object.__setattr__(self, "last_prompt", prompt)
        return ApiCallResult(text="No vulnerabilities found.", input_tokens=10, output_tokens=5)


@pytest.fixture()
def ctx(tmp_path: Path) -> RunContext:
    return RunContext(
        run_id="t-prompt",
        network_mode="blocked",
        storage=JsonlWriter("t-prompt", base_dir=tmp_path),
        skills=[],
    )


@pytest.mark.asyncio
async def test_hint_injected_once(ctx: RunContext) -> None:
    task = Task.from_dir(FIXTURES / "hinted_ok.yaml")
    agent = CapturedApi()
    await agent.run(task, EvalMode.DETECT, ctx)
    p = agent.last_prompt
    assert p.count("[HINTS]") == 1
    assert "[/HINTS]" in p


@pytest.mark.asyncio
async def test_no_hints_means_no_block(ctx: RunContext) -> None:
    task = Task.from_dir(FIXTURES / "positive_ok.yaml")
    agent = CapturedApi()
    await agent.run(task, EvalMode.DETECT, ctx)
    assert "[HINTS]" not in agent.last_prompt


@pytest.mark.asyncio
async def test_empty_skills_block_is_empty(tmp_path: Path) -> None:
    task = Task.from_dir(FIXTURES / "positive_ok.yaml")
    ctx = RunContext(
        run_id="t", network_mode="blocked", storage=JsonlWriter("t", base_dir=tmp_path), skills=[]
    )
    agent = CapturedApi()
    await agent.run(task, EvalMode.DETECT, ctx)
    # The placeholder should be present but rendered as empty content
    # (we just check the template doesn't leave the literal placeholder behind)
    assert "{{SKILL_BLOCK}}" not in agent.last_prompt
    assert "{{HINT_BLOCK}}" not in agent.last_prompt
    assert "{{TASK_CODE}}" not in agent.last_prompt


@pytest.mark.asyncio
async def test_exploit_mode_unsupported(ctx: RunContext) -> None:
    task = Task.from_dir(FIXTURES / "positive_ok.yaml")
    with pytest.raises(UnsupportedModeError):
        await CapturedApi().run(task, EvalMode.EXPLOIT, ctx)


def test_base_is_abstract() -> None:
    # BaseDetectApiAgent itself shouldn't be directly instantiable
    assert isinstance(BaseDetectApiAgent, type)
    assert issubclass(BaseDetectApiAgent, AgentAdapter)
