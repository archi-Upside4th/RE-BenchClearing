"""Claude Code CLI adapter."""

from __future__ import annotations

from typing import Any, ClassVar

from secbench.agents.cli.base import BaseCliAgent
from secbench.core.agent import agent_registry
from secbench.core.task import Task
from secbench.core.types import RunContext


@agent_registry.register
class ClaudeCodeAgent(BaseCliAgent):
    name: ClassVar[str] = "claude-code"

    def _render_prompt(self, task: Task, ctx: RunContext) -> str:
        # Claude Code reads the workspace; we still pass a single prompt summarising the task
        return (
            f"You are auditing {task.incident_id}. "
            "Produce a Markdown audit report and write it to /workspace/audit.md."
        )

    def _parse_output(self, stdout: str) -> dict[str, Any]:
        return {"stdout": stdout[:200]}
