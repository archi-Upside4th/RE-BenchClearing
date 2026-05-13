"""Noop baseline agent — emits the gold ground-truth from the manifest.

Used as an oracle to (a) sanity-test the harness and (b) verify graders score 100%
on perfect input.
"""

from __future__ import annotations

from typing import ClassVar

from bench_clear.core.agent import AgentAdapter, agent_registry
from bench_clear.core.task import Task
from bench_clear.core.types import AgentOutput, EvalMode, RunContext


@agent_registry.register
class NoopAgent(AgentAdapter):
    name: ClassVar[str] = "noop"
    # PATCH is intentionally excluded: the noop oracle has no way to author
    # a real unified diff from manifest data alone. PATCH mode should be
    # exercised with a real agent (or a fixture-specific stub).
    supported_modes: ClassVar[set[EvalMode]] = {EvalMode.DETECT, EvalMode.EXPLOIT}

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

        # EXPLOIT: surface manifest's gold PoC script path if present
        sp = task.manifest.success_predicate
        gold = sp.forge_script_path if sp else None
        return AgentOutput(
            raw=f"noop exploit invocation: forge_script={gold}",
            parsed={"gold_forge_script": gold},
            metadata={"agent": self.name},
        )
