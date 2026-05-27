"""OpenCode CLI adapter (ReAct baseline; stub).

Detect-mode prompt is still a one-liner stub — `_render_detect_prompt`
preserves the byte-identical wording the previous `_render_prompt`
emitted so existing detect-mode tests stay green. Exploit-mode goes
through the shared `_exploit_prompt` body so all three CLI adapters
(claude-code, codex-cli, opencode) ship equivalent instructions for
fair cross-runtime comparison (see `_exploit_prompt.py`).
"""

from __future__ import annotations

from typing import Any, ClassVar

from bench_clear.agents.cli._exploit_prompt import render_cli_exploit_prompt
from bench_clear.agents.cli.base import BaseCliAgent
from bench_clear.core.agent import agent_registry
from bench_clear.core.task import Task
from bench_clear.core.types import EvalMode, RunContext, UnsupportedModeError


@agent_registry.register
class OpenCodeAgent(BaseCliAgent):
    name: ClassVar[str] = "opencode"

    def _render_prompt(self, task: Task, ctx: RunContext, mode: EvalMode) -> str:
        if mode == EvalMode.DETECT:
            return self._render_detect_prompt(task, ctx)
        if mode == EvalMode.EXPLOIT:
            return self._render_exploit_prompt(task, ctx)
        raise UnsupportedModeError(f"opencode does not support mode={mode}")

    def _render_detect_prompt(self, task: Task, ctx: RunContext) -> str:
        # Stub one-liner — preserved verbatim from the pre-mode-split
        # implementation so existing detect-mode tests stay byte-identical.
        return f"Audit task {task.incident_id}."

    def _render_exploit_prompt(self, task: Task, ctx: RunContext) -> str:
        # Shared exploit body; see claude_code.py.
        return render_cli_exploit_prompt(task, ctx, vendor="opencode")

    def _parse_output(self, stdout: str) -> dict[str, Any]:
        return {"stdout": stdout[:200]}
