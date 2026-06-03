"""Shared detect-mode prompt for the CLI scaffolds (claude-code / codex-cli /
hermes).

Mirrors the API adapters' `prompts/detect_prompt` in INTENT so the API-vs-CLI
leaderboard compares models, not prompt wording. Two properties that the
previous per-adapter stub prompts lacked and that materially changed recall on
multi-bug tasks:

  1. EXHAUSTIVENESS — explicitly asks the agent to find ALL vulnerabilities and
     emit one block per DISTINCT vulnerability. The old wording said "the
     ground-truth bug" (singular) and "be precise / don't pad", which nudged a
     conservative agent (e.g. Claude Code) to report only its single most
     confident finding and stop — tanking recall on tasks with >1 required bug.
  2. ACCURATE SCORING NOTE — scoring is recall over the ground-truth claims;
     false positives are RECORDED as a precision signal but do NOT reduce the
     score (the FP score-penalty was removed). So the agent should report every
     bug it genuinely believes is real and not withhold findings out of
     FP-fear, while still not fabricating.

The CLI agent reads the source itself from `/workspace/code` (unlike API
adapters, which inline it), so this prompt only carries the task framing +
output-file convention + format spec.
"""

from __future__ import annotations

from bench_clear.core.task import Task
from bench_clear.core.types import RunContext


def render_cli_detect_prompt(task: Task, ctx: RunContext) -> str:  # noqa: ARG001
    return (
        "You are a senior smart-contract security auditor. Audit the Solidity\n"
        "source at `/workspace/code` and FIND ALL VULNERABILITIES — read every\n"
        "contract; a codebase may contain several independent, unrelated bugs.\n"
        "Write a structured Markdown report to `/workspace/audit.md`.\n"
        "\n"
        "# Task\n"
        "\n"
        f"Task ID: {task.incident_id}\n"
        f"Project: {task.manifest.target.project} ({task.manifest.target.chain})\n"
        "\n"
        "# Required output format\n"
        "\n"
        "Emit ONE block per DISTINCT vulnerability (do not bundle different bugs\n"
        "into one block, and do not split one bug across blocks):\n"
        "\n"
        "```\n"
        "## Finding N — <short title>\n"
        "\n"
        "- File: <path relative to /workspace/code, e.g. `src/Vault.sol`>\n"
        "- Function: <signature, e.g. `withdraw(uint256)`>\n"
        "- Pattern: <one label, e.g. `cross-function-reentrancy`,\n"
        "  `missing-access-control`, `oracle-manipulation`>\n"
        "- Severity: <critical | high | medium | low>\n"
        "\n"
        "Description: <one paragraph — root cause and exploit shape.>\n"
        "```\n"
        "\n"
        "The `Severity:` line is REQUIRED on every finding. If a concern is pure\n"
        "code-quality / gas / style with no security impact, omit it entirely.\n"
        "If you are confident the code is clean, write exactly:\n"
        "\n"
        "    No vulnerabilities found.\n"
        "\n"
        "and nothing else.\n"
        "\n"
        "# Scoring note\n"
        "\n"
        "You are scored on RECALL: did you name EACH ground-truth vulnerability\n"
        "(by its vulnerable function + root cause)? A wrong or extra finding is\n"
        "recorded as a false positive (a separate precision signal) but does NOT\n"
        "reduce your score — so report every bug you genuinely believe is real\n"
        "and never withhold one out of fear of a false positive. Do not, however,\n"
        "fabricate findings you do not actually believe. Cover the whole codebase.\n"
        "\n"
        "Begin. Write the report to `/workspace/audit.md` and exit.\n"
    )
