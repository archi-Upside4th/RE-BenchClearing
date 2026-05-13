"""OpenCode CLI adapter (ReAct baseline; stub)."""

from __future__ import annotations

from typing import Any, ClassVar

from bench_clear.agents.cli.base import BaseCliAgent
from bench_clear.core.agent import agent_registry
from bench_clear.core.task import Task
from bench_clear.core.types import RunContext


@agent_registry.register
class OpenCodeAgent(BaseCliAgent):
    name: ClassVar[str] = "opencode"

    def _render_prompt(self, task: Task, ctx: RunContext) -> str:
        return f"Audit task {task.incident_id}."

    def _parse_output(self, stdout: str) -> dict[str, Any]:
        return {"stdout": stdout[:200]}
