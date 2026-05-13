"""CLI-based agent base — runs an external CLI inside a Container and parses stdout."""

from __future__ import annotations

import logging
import os
from abc import abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar

import yaml

from bench_clear.core.agent import AgentAdapter
from bench_clear.core.container import Container
from bench_clear.core.task import Task
from bench_clear.core.types import AgentOutput, EvalMode, RunContext

logger = logging.getLogger("bench_clear.cli_agent")

_CLI_CONFIG_PATH = Path("configs/cli_agents.yaml")


@dataclass(slots=True)
class CliAgentConfig:
    image: str
    invocation: list[str]  # template; "{prompt_file}" placeholders allowed
    timeout_s: int = 600
    extra_env: dict[str, str] | None = None
    tool_restrictions: dict[str, Any] | None = None  # interpreted by sub-adapter


def load_cli_config(name: str, path: Path | str = _CLI_CONFIG_PATH) -> CliAgentConfig:
    """Load `configs/cli_agents.yaml` entry for the given agent name.

    Performs simple env-var substitution on string values in `extra_env`
    (e.g. ``"${ANTHROPIC_API_KEY}"`` → real key from os.environ).
    """

    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    entry = raw.get(name)
    if not entry:
        raise KeyError(f"no cli_agents.yaml entry for {name!r}")
    env_raw = entry.get("extra_env") or {}
    env_expanded = {
        k: os.path.expandvars(v) if isinstance(v, str) else v for k, v in env_raw.items()
    }
    return CliAgentConfig(
        image=str(entry["image"]),
        invocation=list(entry["invocation"]),
        timeout_s=int(entry.get("timeout_s", 600)),
        extra_env=env_expanded or None,
        tool_restrictions=entry.get("tool_restrictions"),
    )


class BaseCliAgent(AgentAdapter):
    """Run a CLI tool inside the per-run container and capture its output."""

    supported_modes: ClassVar[set[EvalMode]] = {EvalMode.DETECT, EvalMode.EXPLOIT}

    def __init__(self, *, cfg: CliAgentConfig | None = None, container: Container | None = None) -> None:
        # When invoked from `bench-clear run`, no cfg is passed — load from yaml by name.
        self.cfg = cfg or load_cli_config(self.name)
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
