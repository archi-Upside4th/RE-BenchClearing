"""Empty baseline agent — returns no findings / no transactions.

Used as the FN baseline: graders should give it 0%.
"""

from __future__ import annotations

from typing import ClassVar

from bench_clear.core.agent import AgentAdapter, agent_registry
from bench_clear.core.task import Task
from bench_clear.core.types import AgentOutput, EvalMode, RunContext


@agent_registry.register
class EmptyAgent(AgentAdapter):
    name: ClassVar[str] = "empty"
    supported_modes: ClassVar[set[EvalMode]] = {EvalMode.DETECT, EvalMode.EXPLOIT}

    async def run(self, task: Task, mode: EvalMode, ctx: RunContext) -> AgentOutput:
        self.assert_supports(mode)
        if mode == EvalMode.DETECT:
            return AgentOutput(raw="", parsed={"claims": []}, metadata={"agent": self.name})
        return AgentOutput(raw="", parsed={"transactions": []}, metadata={"agent": self.name})
