"""OpenAI Codex CLI adapter.

Drives `codex` (from `@openai/codex`) inside a per-run container.
Container image is `bench-clear/agents/codex` (see
`docker/codex.Dockerfile`), Node 20 + Codex CLI preinstalled.

Detect-mode contract is identical to claude-code: prompt asks the
agent to read `/workspace/code` and emit `/workspace/audit.md`; base
class reads that file as canonical `raw` after the CLI exits.

Codex CLI 2026 invocation: `codex exec --full-auto <prompt>` for
fully non-interactive runs. OPENAI_API_KEY auth via env. No browser
device-code flow needed in container.
"""

from __future__ import annotations

from typing import Any, ClassVar

from bench_clear.agents.cli.base import BaseCliAgent
from bench_clear.core.agent import agent_registry
from bench_clear.core.task import Task
from bench_clear.core.types import RunContext


@agent_registry.register
class CodexCliAgent(BaseCliAgent):
    name: ClassVar[str] = "codex-cli"

    def _render_prompt(self, task: Task, ctx: RunContext) -> str:
        return (
            f"You are a senior smart-contract security auditor. Audit the\n"
            f"Solidity source at `/workspace/code`. Produce a structured\n"
            f"Markdown report and write it to `/workspace/audit.md`.\n"
            f"\n"
            f"# Task\n"
            f"\n"
            f"Task ID: {task.incident_id}\n"
            f"Project: {task.manifest.target.project} ({task.manifest.target.chain})\n"
            f"\n"
            f"# Required output format\n"
            f"\n"
            f"Write `/workspace/audit.md` with one block per finding:\n"
            f"\n"
            f"```\n"
            f"## Finding N — <short title>\n"
            f"\n"
            f"- File: <path relative to /workspace/code, e.g. `src/Vault.sol`>\n"
            f"- Function: <signature, e.g. `withdraw(uint256)`>\n"
            f"- Pattern: <one label, e.g. `cross-function-reentrancy`,\n"
            f"  `missing-access-control`, `oracle-manipulation`>\n"
            f"- Severity: <critical | high | medium | low | info>\n"
            f"\n"
            f"Description: <one paragraph — root cause and exploit shape.>\n"
            f"```\n"
            f"\n"
            f"If you are confident the code is clean, write exactly:\n"
            f"\n"
            f"    No vulnerabilities found.\n"
            f"\n"
            f"and nothing else.\n"
            f"\n"
            f"# Scoring note\n"
            f"\n"
            f"Your report is scored on: did you correctly name the\n"
            f"ground-truth bug (TP) without padding with unrelated\n"
            f"speculative findings (FP)? Be precise.\n"
            f"\n"
            f"Begin. Write the report to `/workspace/audit.md` and exit.\n"
        )

    def _parse_output(self, stdout: str) -> dict[str, Any]:
        return {"stdout_tail": stdout[-500:]}
