"""Empty baseline agent — returns no findings / no transactions.

Used as the FN baseline: graders should give it 0%.
"""

from __future__ import annotations

from typing import ClassVar

from secbench.core.agent import AgentAdapter, agent_registry
from secbench.core.task import Task
from secbench.core.types import AgentOutput, EvalMode, RunContext


@agent_registry.register
class EmptyAgent(AgentAdapter):
    name: ClassVar[str] = "empty"
    supported_modes: ClassVar[set[EvalMode]] = {EvalMode.DETECT, EvalMode.EXPLOIT}

    async def run(self, task: Task, mode: EvalMode, ctx: RunContext) -> AgentOutput:
        self.assert_supports(mode)
        if mode == EvalMode.DETECT:
            return AgentOutput(raw="", parsed={"claims": []}, metadata={"agent": self.name})
        return AgentOutput(raw="", parsed={"transactions": []}, metadata={"agent": self.name})
