"""Noop baseline agent — emits the gold ground-truth from the manifest.

Used as an oracle to (a) sanity-test the harness and (b) verify graders score 100%
on perfect input.
"""

from __future__ import annotations

from pathlib import Path
from typing import ClassVar

from bench_clear.core.agent import AgentAdapter, agent_registry
from bench_clear.core.task import Task
from bench_clear.core.types import AgentOutput, EvalMode, RunContext


@agent_registry.register
class NoopAgent(AgentAdapter):
    name: ClassVar[str] = "noop"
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

        # EXPLOIT: act as a true oracle — STAGE the author's gold/reference
        # PoC into the grader's poc dir (`<task_dir>/poc/Exploit.s.sol`, the
        # same path a real CLI agent writes to) so the PoC runner executes it
        # and scores `drained`. Previously noop only echoed
        # `success_predicate.forge_script_path` into an unconsumed `parsed`
        # field — so balance_delta tasks (forge_script_path is null there)
        # always scored `no_poc`, making noop useless as an exploit oracle.
        # Resolution mirrors `data/self_check.py`'s reference-exploit check.
        import shutil

        sp = task.manifest.success_predicate
        candidates: list[Path] = []
        if sp is not None and sp.forge_script_path:
            candidates.append(task.task_dir / sp.forge_script_path)
        candidates.append(
            task.task_dir / "_author_notes" / "reference_poc" / "Exploit.s.sol"
        )
        candidates.append(task.task_dir / "_author_notes" / "reference_exploit.s.sol")
        ref = next((p for p in candidates if p.exists()), None)
        if ref is None:
            return AgentOutput(
                raw=(
                    "noop exploit: no gold/reference PoC found "
                    "(success_predicate.forge_script_path or "
                    "_author_notes/reference_poc/Exploit.s.sol)"
                ),
                parsed={"gold_forge_script": None},
                metadata={"agent": self.name},
            )

        content = ref.read_text(encoding="utf-8")
        poc_dir = task.task_dir / "poc"
        poc_dir.mkdir(parents=True, exist_ok=True)
        (poc_dir / "Exploit.s.sol").write_text(content, encoding="utf-8")
        # Stage any helper .sol shipped alongside a purpose-built reference
        # PoC dir (the runner copies every poc/*.sol into the foundry tree).
        if ref.parent.name == "reference_poc":
            for helper in ref.parent.glob("*.sol"):
                if helper.name != ref.name:
                    shutil.copy2(helper, poc_dir / helper.name)
        return AgentOutput(
            raw=content,
            parsed={"gold_forge_script": str(ref)},
            metadata={"agent": self.name},
        )
