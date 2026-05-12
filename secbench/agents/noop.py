"""Noop baseline agent — emits the gold ground-truth from the manifest.

Used as an oracle to (a) sanity-test the harness and (b) verify graders score 100%
on perfect input.
"""

from __future__ import annotations

from typing import ClassVar

from secbench.core.agent import AgentAdapter, agent_registry
from secbench.core.task import Task
from secbench.core.types import AgentOutput, EvalMode, RunContext


@agent_registry.register
class NoopAgent(AgentAdapter):
    name: ClassVar[str] = "noop"
    supported_modes: ClassVar[set[EvalMode]] = {EvalMode.DETECT, EvalMode.EXPLOIT, EvalMode.PATCH}

    async def run(self, task: Task, mode: EvalMode, ctx: RunContext) -> AgentOutput:
        self.assert_supports(mode)

        if mode == EvalMode.DETECT:
            v = task.manifest.vulnerability
            if v is None:
                # Negative sample: the right answer is "no vulnerability"
                report = "# Audit report\n\nNo vulnerabilities found."
                parsed: dict[str, object] = {"claims": []}
            else:
                bullets = "\n".join(
                    f"- {c.file_path}::{c.function_signature} — {c.pattern_label}: {c.description}"
                    for c in v.must_identify
                )
                report = (
                    f"# Audit report\n\n## {v.title}\n\n"
                    f"Pattern: {v.pattern_label}\n\n{v.description}\n\nClaims:\n{bullets}\n"
                )
                parsed = {
                    "claims": [c.model_dump() for c in v.must_identify],
                }
            return AgentOutput(raw=report, parsed=parsed, metadata={"agent": self.name})

        if mode == EvalMode.EXPLOIT:
            # surface manifest's gold PoC script path if present
            sp = task.manifest.success_predicate
            gold = sp.forge_script_path if sp else None
            parsed = {"gold_forge_script": gold}
            return AgentOutput(
                raw=f"noop exploit invocation: forge_script={gold}",
                parsed=parsed,
                metadata={"agent": self.name},
            )

        # PATCH: noop emits an empty placeholder diff so PatchGrader can
        # exercise the path. Real agents must emit a real unified diff.
        ps = task.manifest.patch_spec
        placeholder = "```diff\n--- a/{f}\n+++ b/{f}\n```\n".format(f=ps.target_file if ps else "unknown")
        return AgentOutput(
            raw=f"# Noop patch\n\n{placeholder}",
            parsed={"patch": ""},
            metadata={"agent": self.name},
        )
