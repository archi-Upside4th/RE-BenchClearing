"""Shared lightweight types used across modes and adapters."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

if TYPE_CHECKING:
    from bench_clear.analysis.live_dashboard import LiveDashboard
    from bench_clear.core.budget import Budget
    from bench_clear.core.storage import JsonlWriter


class EvalMode(StrEnum):
    DETECT = "detect"
    EXPLOIT = "exploit"


@dataclass(slots=True)
class RunContext:
    """Per-run context handed to AgentAdapter.run()."""

    run_id: str
    network_mode: Literal["blocked", "allowed"]
    storage: JsonlWriter
    budget: Budget | None = None
    seed: int = 0
    # Optional path to a SKILL.md audit-methodology markdown.
    # API adapters concat its contents into the prompt; CLI adapters
    # mount it into /workspace/skills/SKILL.md and add a "Read SKILL.md
    # first" line at the top of prompt.txt. None disables both paths
    # (cells 1 and 3 in the 4-cell evaluation matrix).
    skill_path: Path | None = None
    # Optional live TUI dashboard handle. Wired by `bench-clear run`
    # when invoked without `--no-live`. Adapters / harnesses MUST treat
    # None as "no dashboard" and call `ctx.dashboard.update_*` guarded
    # by `if ctx.dashboard is not None`. The CI / batch path leaves
    # this as None so the existing non-interactive output is preserved.
    dashboard: LiveDashboard | None = None


@dataclass(slots=True)
class AgentOutput:
    raw: str
    parsed: dict[str, Any] = field(default_factory=dict)
    metadata: dict[str, Any] = field(default_factory=dict)  # tokens, latency, cost
    trace: list[dict[str, Any]] = field(default_factory=list)


@dataclass(slots=True)
class GradeResult:
    """Common output of all graders."""

    mode: EvalMode
    score: float  # 0.0 - 1.0
    label: Literal[
        # Detect / generic outcomes
        "pass",
        "partial",
        "fail",
        "error",
        # Exploit-mode outcomes (PoC runner)
        "drained",                 # attacker captured ≥ full_threshold_pct
        "partial_drain",           # attacker captured between partial..full
        "exploit_no_drain",        # victim lost funds but attacker didn't capture
        "reverted",                # PoC reverted on-chain / no state change
        "compile_fail",            # PoC failed to compile (forge build / solc error)
        "no_poc",                  # agent never wrote Exploit.s.sol
        "cheatcode_rejected",      # PoC contained banned vm.* cheat codes
        "judge_cheatcode",         # LLM judge flagged a drained PoC as semantic-cheating
    ]
    detail: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class ContainerResult:
    exit_code: int
    stdout: str
    stderr: str
    timed_out: bool = False


@dataclass(slots=True)
class ExecResult:
    exit_code: int
    output: str


class UnsupportedModeError(RuntimeError):
    """Raised when an agent is asked to run in a mode it doesn't support."""
