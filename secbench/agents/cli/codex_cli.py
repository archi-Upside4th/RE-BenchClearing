"""Codex CLI adapter (stub)."""

from __future__ import annotations

from typing import Any, ClassVar

from secbench.agents.cli.base import BaseCliAgent
from secbench.core.agent import agent_registry
from secbench.core.task import Task
from secbench.core.types import RunContext


@agent_registry.register
class CodexCliAgent(BaseCliAgent):
    name: ClassVar[str] = "codex-cli"

    def _render_prompt(self, task: Task, ctx: RunContext) -> str:
        return f"Audit task {task.incident_id} and write the report to /workspace/audit.md."

    def _parse_output(self, stdout: str) -> dict[str, Any]:
        return {"stdout": stdout[:200]}
