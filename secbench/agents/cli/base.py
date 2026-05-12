"""CLI-based agent base — runs an external CLI inside a Container and parses stdout."""

from __future__ import annotations

import logging
from abc import abstractmethod
from dataclasses import dataclass
from typing import Any, ClassVar

from secbench.core.agent import AgentAdapter
from secbench.core.container import Container
from secbench.core.task import Task
from secbench.core.types import AgentOutput, EvalMode, RunContext

logger = logging.getLogger("secbench.cli_agent")


@dataclass(slots=True)
class CliAgentConfig:
    image: str
    invocation: list[str]  # template; "{prompt_file}" placeholders allowed
    timeout_s: int = 600
    extra_env: dict[str, str] | None = None
    tool_restrictions: dict[str, Any] | None = None  # interpreted by sub-adapter


class BaseCliAgent(AgentAdapter):
    """Run a CLI tool inside the per-run container and capture its output."""

    supported_modes: ClassVar[set[EvalMode]] = {EvalMode.DETECT, EvalMode.EXPLOIT}

    def __init__(self, *, cfg: CliAgentConfig, container: Container | None = None) -> None:
        self.cfg = cfg
        self.container = container

    @abstractmethod
    def _render_prompt(self, task: Task, ctx: RunContext) -> str: ...

    @abstractmethod
    def _parse_output(self, stdout: str) -> dict[str, Any]: ...

    async def run(self, task: Task, mode: EvalMode, ctx: RunContext) -> AgentOutput:
        self.assert_supports(mode)
        prompt = self._render_prompt(task, ctx)

        if self.container is None:
            return AgentOutput(raw=prompt, parsed={}, metadata={"dry_run": True})

        prompt_path = "/workspace/prompt.txt"
        await self.container.exec(["bash", "-lc", f"cat > {prompt_path} <<'EOF'\n{prompt}\nEOF"])

        cmd = [c.replace("{prompt_file}", prompt_path) for c in self.cfg.invocation]
        result = await self.container.run(cmd, timeout=self.cfg.timeout_s)
        return AgentOutput(
            raw=result.stdout,
            parsed=self._parse_output(result.stdout),
            metadata={
                "exit_code": result.exit_code,
                "stderr_tail": result.stderr[-1000:],
                "timed_out": result.timed_out,
            },
        )
