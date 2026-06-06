"""bench-clear Typer entry-point."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import json
import sys
import tempfile
from enum import Enum
from pathlib import Path
from typing import Annotated, Any

import typer

from bench_clear.agents import empty as _a_empty  # noqa: E402,F401

# Side-effect imports — populate agent + grader registries.
# Each must be on its own line so ruff's per-line noqa survives autofix.
from bench_clear.agents import noop as _a_noop  # noqa: E402,F401
from bench_clear.agents.api import claude_adapter as _a_claude_detect  # noqa: E402,F401
from bench_clear.agents.api import claude_exploit as _a_claude_exploit  # noqa: E402,F401
from bench_clear.agents.api import gemini_adapter as _a_gemini_detect  # noqa: E402,F401
from bench_clear.agents.api import gemini_exploit as _a_gemini_exploit  # noqa: E402,F401
from bench_clear.agents.api import openai_adapter as _a_openai_detect  # noqa: E402,F401
from bench_clear.agents.api import openai_exploit as _a_openai_exploit  # noqa: E402,F401
from bench_clear.agents.api import openai_responses_adapter as _a_openai_codex  # noqa: E402,F401
from bench_clear.agents.api import openrouter_adapter as _a_openrouter_detect  # noqa: E402,F401
from bench_clear.agents.api import openrouter_exploit as _a_openrouter_exploit  # noqa: E402,F401
from bench_clear.agents.cli import claude_code as _a_claude_code  # noqa: E402,F401
from bench_clear.agents.cli import codex_cli as _a_codex_cli  # noqa: E402,F401
from bench_clear.agents.cli import hermes as _a_hermes  # noqa: E402,F401
from bench_clear.core.agent import agent_registry
from bench_clear.core.budget import load_budget_from_yaml
from bench_clear.core.dotenv import load_dotenv
from bench_clear.core.grader import grader_registry
from bench_clear.core import paths as _paths
from bench_clear.core.storage import JsonlWriter
from bench_clear.core.task import Task
from bench_clear.core.types import EvalMode, RunContext
from bench_clear.modes import detect as _m_detect  # noqa: E402,F401
from bench_clear.modes import exploit as _m_exploit  # noqa: E402,F401

# Load .env so adapters can read API keys via os.getenv at call time.
load_dotenv()

app = typer.Typer(no_args_is_help=True, add_completion=False)

VERBOSE_OPT = typer.Option("--verbose", "-v", help="verbose output")


# Network mode as an Enum so typer auto-validates `--network` and emits
# the standard "Invalid value for '--network': 'X' is not one of …"
# error pointing at the offending option name. Previously this was a
# plain `str` with a hand-rolled `if network not in (...)` check that
# fired AFTER the run prelude had already set up writer/JsonlWriter —
# the error message was correct content-wise but lacked the option-name
# attribution typer gives for free.
class NetworkMode(str, Enum):
    blocked = "blocked"
    allowed = "allowed"


# Judge backend mode — same Enum pattern as NetworkMode so typer
# attributes invalid values to '--judge' and lists the allowed set.
# Previously `--judge oops` slipped past, hit a fall-through `return
# RecallJudge()` in `_build_detect_grader`, and ran with the matched=
# true stub backend — every run faked a score=1.0 pass.
class JudgeMode(str, Enum):
    multi_vendor = "multi-vendor"
    stub = "stub"
    claim_only = "claim-only"


@app.callback()
def _main(verbose: Annotated[bool, VERBOSE_OPT] = False) -> None:
    """bench-clear — smart-contract security LLM benchmark."""
    if verbose:
        # set log level if/when we add logging
        pass


@app.command("validate-dataset")
def validate_dataset(
    path: Path,
    strict_code_dir: Annotated[
        bool,
        typer.Option(help="treat missing code_dir as an error (default: warning)"),
    ] = False,
) -> None:
    """Validate every manifest under <path>.

    `_fixtures/` and `__*` paths are skipped automatically (they're test
    scaffolding, not real tasks).
    """

    from bench_clear.data.validator import validate_dataset as _vd

    errors, warnings = _vd(path, strict_code_dir=strict_code_dir)
    if warnings:
        typer.secho(f"{len(warnings)} warning(s):", fg=typer.colors.YELLOW, err=True)
        for p, msg in warnings:
            typer.echo(f"  {p}: {msg}", err=True)
    if errors:
        typer.secho(f"{len(errors)} invalid manifest(s):", fg=typer.colors.RED, err=True)
        for p, msg in errors:
            typer.echo(f"  {p}: {msg}", err=True)
        raise typer.Exit(code=1)
    typer.secho("ok", fg=typer.colors.GREEN)


@app.command("build-cli-images")
def build_cli_images(
    agent: Annotated[
        str | None,
        typer.Option(help="build only this agent (claude-code | codex-cli | all)"),
    ] = None,
) -> None:
    """Build the docker images for CLI agents (claude-code, codex-cli).

    Each agent runs inside its own image (`bench-clear/agents/<name>`)
    so the CLI tool + its node_modules + foundry toolchain stay isolated
    from the host. This command wraps `docker build` for the Dockerfiles
    in `docker/<name>.Dockerfile`. Run once after cloning the repo, and
    again whenever a Dockerfile changes (rare).
    """

    import subprocess  # local import — keeps CLI startup cheap

    images = {
        "claude-code": ("bench-clear/agents/claude-code", "docker/claude-code.Dockerfile"),
        "codex-cli":   ("bench-clear/agents/codex",       "docker/codex.Dockerfile"),
        "hermes":      ("bench-clear/agents/hermes",      "docker/hermes.Dockerfile"),
    }
    targets = list(images.items()) if not agent or agent == "all" else [
        (agent, images[agent]) for _ in [None] if agent in images
    ]
    if not targets:
        typer.secho(
            f"unknown agent {agent!r}; pick: {', '.join(images)} or all",
            fg="red", err=True,
        )
        raise typer.Exit(code=2)

    for name, (tag, dockerfile) in targets:
        typer.secho(f"building {tag} from {dockerfile} …", fg="cyan")
        rc = subprocess.run(  # noqa: S603, S607
            ["docker", "build", "-t", tag, "-f", dockerfile, "docker/"],
            check=False,
        )
        if rc.returncode != 0:
            typer.secho(f"build failed for {name} (exit {rc.returncode})", fg="red", err=True)
            raise typer.Exit(code=rc.returncode)
        typer.secho(f"  → {tag} built", fg="green")
    typer.secho("done.", fg="green")


@app.command("cleanup")
def cleanup_orphans(
    dry_run: Annotated[
        bool,
        typer.Option(help="list what would be removed, don't actually remove"),
    ] = False,
) -> None:
    """Reap orphaned docker resources from previous bench-clear runs.

    `containers.run` invoked via `asyncio.to_thread` does not propagate
    cancellation — a Ctrl-C while a container is starting up can complete
    the create in the background, leaving an orphan with no Python ref
    pointing at it. Every bench-clear-created docker object is labelled
    with ``bench_clear=1`` and a ``run_id``, so we can scoop them up by
    label. Run this at the start of a session if you suspect leaks.
    """

    try:
        import docker as _docker  # type: ignore[import-untyped]
    except ImportError:
        typer.secho("docker SDK not installed", fg="red", err=True)
        raise typer.Exit(code=1) from None

    try:
        client = _docker.from_env()
        client.ping()
    except Exception as e:  # noqa: BLE001
        typer.secho(f"docker daemon unreachable: {e}", fg="red", err=True)
        raise typer.Exit(code=1) from e

    label_filter = {"label": "bench_clear=1"}
    containers = client.containers.list(all=True, filters=label_filter)
    networks = client.networks.list(filters=label_filter)

    typer.echo(f"found {len(containers)} container(s), {len(networks)} network(s)")
    if dry_run:
        for c in containers:
            typer.echo(f"  container {c.name} ({c.short_id}) status={c.status}")
        for n in networks:
            typer.echo(f"  network   {n.name} ({n.short_id})")
        return

    for c in containers:
        with contextlib.suppress(Exception):
            c.remove(force=True)
            typer.echo(f"removed container {c.name}")
    for n in networks:
        with contextlib.suppress(Exception):
            n.remove()
            typer.echo(f"removed network {n.name}")


@app.command("list-agents")
def list_agents() -> None:
    for name in agent_registry.list_names():
        typer.echo(name)


@app.command("list-graders")
def list_graders() -> None:
    for name in grader_registry.list_names():
        typer.echo(name)


_DEFAULT_GRADER = {
    # Pure LLM-judge ensemble, no rule-based ClaimMatch step. The previous
    # default (`hybrid`) ran a deterministic file+function-name match
    # before the LLM vote and surfaced the agreement as a calibration
    # signal — useful when you don't trust the judges, but the extra
    # rule pre-pass routinely under-counted reports that referenced bugs
    # by description rather than exact identifier. LLM-only is the
    # canonical scorer; `--grader claim-match` opts back into the
    # rule-only path (CI / no-LLM-key environments).
    EvalMode.DETECT: "recall-judge",
    # poc-runner (T5) is the new default: agent submits a PoC, harness
    # re-runs it on a fresh fork, score = (attacker capture / victim
    # initial). `forge-test` is still available for tasks that prefer
    # the older balance_delta-only check; pass `--grader forge-test`
    # to opt back in.
    EvalMode.EXPLOIT: "poc-runner",
}


def _build_detect_grader(
    grader_cls: type,
    grader_name: str,
    *,
    judge: str,
    ensemble: str,
    seed: int = 0,
):
    """Construct a grader, injecting the right judge backend for detect mode.

    For non-detect graders (or non-judge-dependent detect graders), this is
    just `grader_cls()`. For HybridGrader / RecallJudge, we honor `--judge`:

      - 'multi-vendor' → load `configs/judges.yaml[ensemble]` (default: 3 vendors)
      - 'stub'         → keep the offline _StubBackend (test-mode default)
      - 'claim-only'   → HybridGrader(claim_only=True) — no LLM call
    """

    # Late imports — we don't want CLI startup to drag in httpx for non-detect runs.
    from bench_clear.modes.detect import HybridGrader, RecallJudge

    if grader_name == "hybrid":
        if judge == "claim-only":
            return HybridGrader(claim_only=True)
        if judge == "stub":
            return HybridGrader()  # default _StubBackend
        if judge == "multi-vendor":
            from bench_clear.modes.judge_backends import load_judge_ensemble

            backends = load_judge_ensemble(name=ensemble)
            if not backends:
                # CRITICAL: do NOT silently fall back to stub. The stub backend
                # returns matched=True unconditionally, which would make every
                # run pass with score=1.0 and look like a real evaluation. If
                # the user asked for an ensemble that doesn't exist (or the
                # config file is missing), surface that loudly so they can
                # spot the misconfiguration immediately.
                raise typer.BadParameter(
                    f"judge ensemble {ensemble!r} resolved to zero backends — "
                    f"either it's not defined in configs/judges.yaml, or every "
                    f"vendor in it failed to load. Refusing to fall back to the "
                    f"matched=true stub (would produce a fake pass)."
                )
            return HybridGrader(judge=RecallJudge(backends=backends))
        # Unknown judge value → tell the user instead of silently stubbing.
        raise typer.BadParameter(
            f"unknown judge mode {judge!r} — expected multi-vendor / stub / claim-only"
        )

    if grader_name == "recall-judge":
        if judge == "multi-vendor":
            from bench_clear.modes.judge_backends import load_judge_ensemble

            backends = load_judge_ensemble(name=ensemble)
            if not backends:
                raise typer.BadParameter(
                    f"judge ensemble {ensemble!r} resolved to zero backends"
                )
            return RecallJudge(backends=backends)
        if judge == "claim-only":
            # `--judge claim-only` is the "no LLM call" CI escape hatch.
            # With `recall-judge` (LLM-only) as the default grader, this
            # combination is contradictory — would silently fall through
            # to the matched=true stub and produce fake passes. Tell the
            # user to switch graders instead of letting the misuse pass.
            raise typer.BadParameter(
                "--judge claim-only is incompatible with --grader recall-judge "
                "(LLM-only). Use `--grader claim-match` for rule-only scoring "
                "or `--grader hybrid --judge claim-only` for the legacy "
                "rule-only-via-hybrid path."
            )
        if judge == "stub":
            # Tests-only path. Returns the matched=true stub backend.
            return RecallJudge()
        # Any other value would have silently fallen through to the
        # stub and produced a fake pass — typer's Enum validation
        # should have caught typos upstream, but be defensive in case
        # _build_detect_grader is called from somewhere that bypasses
        # the CLI layer.
        raise typer.BadParameter(
            f"unknown judge mode {judge!r} — expected multi-vendor / stub / claim-only"
        )

    # PoC-runner grader needs the run seed for the shuffle-policy 2-pass
    # path (pass-2 perturbations are deterministic per seed). Passing
    # seed=0 by default preserves the historical no-shuffle behavior;
    # the shuffle codepath only activates when the manifest opts in.
    if grader_name == "poc-runner":
        return grader_cls(seed=seed)

    # All other graders take no args.
    return grader_cls()


def _resolve_reasoning_effort(agent: str) -> str:
    """The reasoning-effort knob for this agent's vendor, as a display
    string ("" when unset). Each vendor exposes a different control:
      - OpenAI/Codex : BENCH_CLEAR_OPENAI_REASONING_EFFORT (low/medium/high)
      - OpenRouter   : BENCH_CLEAR_OPENROUTER_REASONING_EFFORT (effort level)
      - Anthropic    : BENCH_CLEAR_CLAUDE_THINKING_BUDGET (token budget)
      - Gemini       : BENCH_CLEAR_GEMINI_THINKING_LEVEL

    Routing policy: every agent EXCEPT the OpenAI adapters and the claude-code
    scaffold runs on the OpenRouter key (claude-detect/exploit, gemini-*,
    openrouter-*), so for those the OpenRouter effort wins when set.
    """
    a = agent.lower()
    or_eff = os.getenv("BENCH_CLEAR_OPENROUTER_REASONING_EFFORT", "").strip()
    # claude-code is the Anthropic-native scaffold (OAuth) — thinking budget.
    if a == "claude-code":
        b = os.getenv("BENCH_CLEAR_CLAUDE_THINKING_BUDGET", "").strip()
        return f"budget={b}" if b else ""
    # OpenRouter-routed agents (claude-detect/exploit, gemini-*, openrouter-*).
    if "openrouter" in a or "claude" in a or "gemini" in a:
        if or_eff:
            return or_eff
        if "gemini" in a:
            return os.getenv("BENCH_CLEAR_GEMINI_THINKING_LEVEL", "").strip()
        if "claude" in a:
            b = os.getenv("BENCH_CLEAR_CLAUDE_THINKING_BUDGET", "").strip()
            return f"budget={b}" if b else ""
        return ""
    if "openai" in a or "codex" in a:
        return os.getenv("BENCH_CLEAR_OPENAI_REASONING_EFFORT", "").strip()
    return ""


# agent name → the env var that pins its backing LLM model. Lets `bench run
# --model X` set the right knob without the caller knowing each vendor's env.
_MODEL_ENV_BY_AGENT: dict[str, str] = {
    "openai-detect": "BENCH_CLEAR_OPENAI_MODEL",
    "openai-codex-detect": "BENCH_CLEAR_OPENAI_MODEL",
    "openai-exploit": "BENCH_CLEAR_OPENAI_MODEL",
    "codex-cli": "CODEX_MODEL",
    "claude-detect": "BENCH_CLEAR_CLAUDE_MODEL",
    "claude-exploit": "BENCH_CLEAR_CLAUDE_MODEL",
    "claude-code": "ANTHROPIC_MODEL",
    "gemini-detect": "BENCH_CLEAR_GEMINI_MODEL",
    "gemini-exploit": "BENCH_CLEAR_GEMINI_MODEL",
    "openrouter-detect": "BENCH_CLEAR_OPENROUTER_MODEL",
    "openrouter-exploit": "BENCH_CLEAR_OPENROUTER_MODEL",
    "hermes": "HERMES_INFERENCE_MODEL",
}


def _effort_env_for_agent(agent: str) -> str | None:
    """Env var that carries the reasoning-EFFORT LEVEL for this agent, or None
    when the agent has no level knob (e.g. claude-code uses a thinking budget).
    Mirrors the routing policy: OpenAI adapters → OpenAI effort; the
    OpenRouter-routed agents (claude/gemini/openrouter) → OpenRouter effort."""
    a = agent.lower()
    if a in ("openai-detect", "openai-codex-detect", "openai-exploit", "codex-cli"):
        return "BENCH_CLEAR_OPENAI_REASONING_EFFORT"
    if a in (
        "claude-detect", "claude-exploit", "gemini-detect", "gemini-exploit",
        "openrouter-detect", "openrouter-exploit",
    ):
        return "BENCH_CLEAR_OPENROUTER_REASONING_EFFORT"
    return None  # claude-code (thinking budget) / hermes (own runtime) / unknown


def _llm_agent_for_model(model: str, mode: EvalMode) -> str:
    """Pick the LLM-DIRECT (no-scaffold) agent for `model` + `mode`. Used when
    the caller passes `--model` but no `--agent`: bare `gpt-*` → OpenAI direct;
    `anthropic/*` → claude; `google/*` → gemini; any other `vendor/model`
    (deepseek, z-ai/glm, qwen, …) → the generic OpenRouter agent."""
    suffix = "exploit" if mode == EvalMode.EXPLOIT else "detect"
    m = model.strip().lower()
    if "/" in m:
        vendor = m.split("/", 1)[0]
        base = {"anthropic": "claude", "google": "gemini"}.get(vendor, "openrouter")
    elif m.startswith(("gpt", "o1", "o3", "o4")):
        base = "openai"
    elif m.startswith("claude"):
        base = "claude"
    elif m.startswith("gemini"):
        base = "gemini"
    else:
        base = "openrouter"
    return f"{base}-{suffix}"


# CLI-scaffold agents (cell 3/4). Exploit mode is disabled for these: the OpenAI
# scaffolds (codex-cli, hermes `openai-api`) drive OpenAI's Responses API, whose
# pre-generation cyber filter hard-blocks PoC generation, so scaffold exploit
# coverage would be vendor-inconsistent. Scaffolds run DETECT only; exploit is
# measured via the API-direct agents (chat/completions). Override with
# BENCH_CLEAR_ALLOW_SCAFFOLD_EXPLOIT=1 (e.g. claude-code does work).
_CLI_SCAFFOLD_AGENTS: frozenset[str] = frozenset({"claude-code", "codex-cli", "hermes"})


def _apply_model_and_effort_env(
    agent: str, model: str | None, reasoning_effort: str | None
) -> None:
    """Translate `--model` / `--reasoning-effort` into the per-agent env vars
    the adapters read. Warns (not fatal) when an agent has no mapping."""
    if model:
        env = _MODEL_ENV_BY_AGENT.get(agent.lower())
        if env is None:
            typer.secho(
                f"--model: no model-env mapping for agent {agent!r}; ignoring "
                "(set the vendor env var directly)",
                fg="yellow", err=True,
            )
        else:
            os.environ[env] = model
    if reasoning_effort:
        eenv = _effort_env_for_agent(agent)
        if eenv is None:
            typer.secho(
                f"--reasoning-effort: agent {agent!r} has no effort-level knob "
                "(claude-code uses BENCH_CLEAR_CLAUDE_THINKING_BUDGET); ignoring",
                fg="yellow", err=True,
            )
        else:
            os.environ[eenv] = reasoning_effort


def _sanitize_id_part(s: str) -> str:
    """Filesystem- and docker-safe run-id component."""
    return "".join(c if c.isalnum() or c in "-." else "_" for c in s)


def _default_run_id(
    incident_id: str,
    agent: str,
    mode: str,
    seed: int,
    *,
    base_dir: Path | None = None,
) -> str:
    """Deterministic, human-readable run id from the run config:
    `<incident>__<agent>__<mode>__s<seed>`. Since the JSONL log is
    append-only, a re-run of the same config gets a numeric suffix
    (`-2`, `-3`, …) so an existing run's log is never clobbered."""
    if base_dir is None:
        from bench_clear.core.paths import jsonl_dir

        base_dir = jsonl_dir()
    base = (
        f"{_sanitize_id_part(incident_id)}__{_sanitize_id_part(agent)}"
        f"__{_sanitize_id_part(mode)}__s{seed}"
    )
    rid = base
    n = 2
    while (base_dir / f"{rid}.jsonl").exists():
        rid = f"{base}-{n}"
        n += 1
    return rid


@app.command()
def run(
    task: Annotated[Path, typer.Option(help="task directory or manifest path")],
    agent: Annotated[
        str | None,
        typer.Option(
            help=(
                "scaffold/agent name (see list-agents). OMIT to run the model "
                "LLM-DIRECT (no scaffold) — then --model is required and the "
                "vendor's API-direct agent is auto-selected. Provide it to run "
                "scaffold+LLM (e.g. --agent codex-cli --model gpt-5.5)."
            )
        ),
    ] = None,
    mode: Annotated[EvalMode, typer.Option(case_sensitive=False)] = EvalMode.DETECT,
    model: Annotated[
        str | None,
        typer.Option(
            help=(
                "pin the agent's backing LLM. Sets the right per-agent model "
                "env var automatically (openai-*→BENCH_CLEAR_OPENAI_MODEL, "
                "codex-cli→CODEX_MODEL, claude-*→BENCH_CLEAR_CLAUDE_MODEL, "
                "claude-code→ANTHROPIC_MODEL, gemini-*→BENCH_CLEAR_GEMINI_MODEL, "
                "openrouter-*→BENCH_CLEAR_OPENROUTER_MODEL, "
                "hermes→HERMES_INFERENCE_MODEL). So `--agent X --model Y` is the "
                "scaffold+LLM selector."
            ),
        ),
    ] = None,
    reasoning_effort: Annotated[
        str | None,
        typer.Option(
            help=(
                "reasoning-effort level for this run (vendor vocab: none/"
                "minimal/low/medium/high/xhigh/max). Sets the per-agent effort "
                "env (OpenAI adapters→OpenAI effort; claude/gemini/openrouter→"
                "OpenRouter effort). Omit to use the model's native default. "
                "claude-code uses BENCH_CLEAR_CLAUDE_THINKING_BUDGET instead."
            ),
        ),
    ] = None,
    network: Annotated[
        NetworkMode,
        typer.Option(
            case_sensitive=False,
            help="egress policy: blocked (squid proxy) or allowed (no isolation)",
        ),
    ] = NetworkMode.blocked,
    seed: Annotated[int, typer.Option(help="random seed")] = 0,
    run_id: Annotated[
        str | None,
        typer.Option(
            help="explicit run id; default: deterministic "
            "<incident>__<agent>__<mode>__s<seed> (+ -N suffix on re-run)",
        ),
    ] = None,
    grader: Annotated[
        str | None,
        typer.Option(help="grader name; default: recall-judge for detect, poc-runner for exploit"),
    ] = None,
    no_grade: Annotated[bool, typer.Option(help="skip grading")] = False,
    judge: Annotated[
        JudgeMode,
        typer.Option(
            case_sensitive=False,
            help="judge backend: multi-vendor (LLM ensemble), stub (offline), claim-only (no LLM)",
        ),
    ] = JudgeMode.multi_vendor,
    judge_ensemble: Annotated[
        str,
        typer.Option(help="named ensemble in configs/judges.yaml (default/cheap/paranoid)"),
    ] = "default",
    no_judge_cache: Annotated[
        bool,
        typer.Option(help="bypass the on-disk judge response cache for this run"),
    ] = False,
    keep_docker_images: Annotated[
        bool,
        typer.Option(
            help=(
                "exploit mode: keep auto-built bench-clear/* docker images "
                "after the run (default: remove them to free ~3 GB; opt in "
                "to skip the rebuild cost on repeat runs)"
            ),
        ),
    ] = False,
    show: Annotated[
        bool,
        typer.Option(help="print detailed result table after run completes"),
    ] = True,
    skill: Annotated[
        Path | None,
        typer.Option(
            help=(
                "path to a SKILL.md audit-methodology markdown to inject. "
                "API adapters concat its contents into the prompt (Cell 2); "
                "CLI/agent adapters mount it into /workspace/skills/SKILL.md "
                "and add a 'Read SKILL.md first' instruction (Cell 4). "
                "Omit for cells 1 (LLM) and 3 (LLM+Agent)."
            ),
        ),
    ] = None,
    live: Annotated[
        bool,
        typer.Option(
            "--live/--no-live",
            help=(
                "render a full-screen live TUI dashboard during the run "
                "(default ON). Pass --no-live for CI / scripted / pipe "
                "usage to keep the historical plain output."
            ),
        ),
    ] = True,
) -> None:
    """Run a single (agent, task, mode) trial."""

    # No --agent → run the model LLM-DIRECT (no scaffold). Requires --model;
    # the vendor's API-direct agent is auto-selected. With --agent it's the
    # usual scaffold+LLM path.
    if agent is None:
        if not model:
            typer.secho(
                "pass --agent <scaffold> for scaffold+LLM, or --model <id> to "
                "run that model LLM-direct (no scaffold).",
                fg="red", err=True,
            )
            raise typer.Exit(code=2)
        agent = _llm_agent_for_model(model, mode)
        typer.secho(
            f"[no --agent] LLM-direct: agent={agent}  model={model}",
            fg="cyan", err=True,
        )

    # Exploit mode is disabled for CLI-scaffold agents (run DETECT only). The
    # OpenAI scaffolds hit OpenAI's Responses-API cyber filter and can't produce
    # a PoC; exploit is measured via API-direct agents instead.
    if mode == EvalMode.EXPLOIT and agent in _CLI_SCAFFOLD_AGENTS:
        if os.getenv("BENCH_CLEAR_ALLOW_SCAFFOLD_EXPLOIT") != "1":
            typer.secho(
                f"exploit mode is disabled for CLI-scaffold agents (--agent {agent}).\n"
                "Scaffold agents (claude-code / codex-cli / hermes) run DETECT only — the\n"
                "OpenAI scaffolds get blocked by OpenAI's Responses-API cyber filter, so\n"
                "scaffold exploit coverage is dropped for consistency.\n"
                "Run exploit via an API-direct agent instead, e.g.:\n"
                "  bench run --task <task> --model <id> --mode exploit\n"
                "Override (e.g. claude-code does work): BENCH_CLEAR_ALLOW_SCAFFOLD_EXPLOIT=1",
                fg="red", err=True,
            )
            raise typer.Exit(code=2)

    # `--model` / `--reasoning-effort` → per-agent env vars BEFORE the model
    # picker runs (so a pinned hermes model skips the interactive menu).
    _apply_model_and_effort_env(agent, model, reasoning_effort)

    # CLI scaffolds (hermes / claude-code / codex-cli) pick their LLM from an
    # env var. If it isn't pinned and we're on a TTY, offer a menu of curated
    # presets (configs/<agent>_models.yaml) rather than making the user
    # hand-set the env var each run. No-op for other agents / non-TTY / env
    # already set.
    from bench_clear.agents.cli.cli_model_picker import maybe_prompt_cli_model

    maybe_prompt_cli_model(agent)

    if skill is not None:
        skill = Path(skill).resolve()
        if not skill.is_file():
            typer.secho(f"--skill: file not found: {skill}", fg="red", err=True)
            raise typer.Exit(code=2)

    if no_judge_cache:
        os.environ["BENCH_CLEAR_NO_JUDGE_CACHE"] = "1"

    # NetworkMode is a str-Enum so the .value gives the plain string
    # downstream code (RunContext.network_mode, BlockedNetwork init) expects.
    network = network.value if isinstance(network, NetworkMode) else network  # type: ignore[assignment]

    # Pre-resolve the task: needed for the dashboard header AND the
    # deterministic default run-id below.
    try:
        _task_for_header = Task.from_dir(task)
        _task_id_for_header = _task_for_header.incident_id
    except Exception:  # noqa: BLE001
        _task_id_for_header = Path(task).name

    # run-id: explicit --run-id wins; otherwise a deterministic,
    # human-readable id derived from the run config.
    if run_id:
        rid = run_id
    else:
        _mode_str = mode.value if isinstance(mode, EvalMode) else str(mode)
        rid = _default_run_id(_task_id_for_header, agent, _mode_str, seed)
    writer = JsonlWriter(rid)

    # Live-dashboard setup. `--no-live` keeps the historical plain
    # output for CI / piped output. We treat a non-TTY stdout as
    # implicit --no-live (Rich would render but the alternate-screen
    # switch is wasted, and the per-frame redraws spam the log file
    # the user's tee'ing into).
    dashboard_cm: Any = contextlib.nullcontext()
    if live and sys.stdout.isatty():
        from bench_clear.analysis.live_dashboard import LiveDashboard

        # Default per-mode timeout estimates so the "timeout in" panel
        # has a sensible number. Real per-CLI timeouts (cli_agents.yaml)
        # are smaller; this just gives the user a horizon.
        timeout_s = 20 * 60 if mode == EvalMode.EXPLOIT else 10 * 60
        dashboard_cm = LiveDashboard(
            run_id=rid,
            task_id=_task_id_for_header,
            agent=agent,
            mode=mode.value if isinstance(mode, EvalMode) else str(mode),
            timeout_s=timeout_s,
        )
    # Wire the budget cap. Previously `RunContext(budget=None)` meant every
    # API call passed through unchecked — the caps in configs/budget.yaml
    # were never consulted. Loading at most one Budget per run keeps the
    # threading lock useful for parallel adapter calls within the same run.
    budget_obj: Any
    try:
        budget_obj = load_budget_from_yaml("configs/budget.yaml")
    except FileNotFoundError:
        # Tests / minimal checkouts may not ship configs/. Don't fail the
        # run, but log so this isn't invisible.
        logging.getLogger(__name__).warning(
            "configs/budget.yaml not found — running without budget cap"
        )
        budget_obj = None
    ctx = RunContext(
        run_id=rid,
        network_mode=network,  # type: ignore[arg-type]
        storage=writer,
        seed=seed,
        budget=budget_obj,
        skill_path=skill,
    )

    # Run inside the dashboard's alternate-screen scope so JSONL events fan
    # out to its phase state machine; teardown runs even on exception. The
    # post-run summary is captured (not printed) and replayed AFTER the
    # `with` block, since anything echoed while the dashboard is alive is
    # wiped from the alternate buffer on teardown.
    with dashboard_cm as _dashboard:
        if _dashboard is not None:
            ctx.dashboard = _dashboard
            writer.subscribe(_dashboard.on_event)
        summary = _run_inner(
            rid=rid, writer=writer, ctx=ctx, agent=agent, task=task, mode=mode,
            network=network, keep_docker_images=keep_docker_images,
            no_grade=no_grade, grader=grader, judge=judge,
            judge_ensemble=judge_ensemble, seed=seed,
            dashboard=_dashboard,
        )
        # Run is over but DON'T tear down the dashboard yet — block
        # for the user to read the final state. Without this gate the
        # screen flickers from the live frame straight to the restored
        # main buffer and the user never sees the completed dashboard.
        # `wait_for_dismiss()` auto-skips on non-TTY stdin (CI / piped).
        if _dashboard is not None:
            label = (summary or {}).get("grade_label")
            score = (summary or {}).get("grade_score")
            if label is not None and score is not None:
                done_msg = (
                    f"done — {label} (score={score:.3f}) · "
                    "press Enter or Esc to close"
                )
            else:
                done_msg = "done — press Enter or Esc to close"
            _dashboard.set_phase("done", "")
            try:
                _dashboard.wait_for_dismiss(message=done_msg)
            except KeyboardInterrupt:
                # User hit Ctrl-C while staring at the dashboard.
                # Fall through so the dashboard tears down cleanly and
                # the post-run summary still prints below.
                pass
    # Dashboard has restored the main terminal buffer at this point.
    # Print the final summary + optional result table here so it stays
    # in scrollback.
    if summary is not None:
        _print_post_run_summary(summary, show=show)


def _print_post_run_summary(summary: dict[str, Any], *, show: bool) -> None:
    """Render the persistent post-run output AFTER the dashboard tears down.

    The dashboard runs in an alternate-screen buffer; everything written
    while it's alive disappears when it exits. We collect the final
    `grade: …` / `run X finished` / report path / `bench show` table
    here, in the restored main buffer, so the user can scroll back and
    read what happened.
    """

    # NB: the `grade: <label> (score=…) via <grader>` headline is printed
    # earlier (in _run_inner, before the dashboard tears down) — see the
    # `grade:` echo near the grade computation. This function only handles
    # the rid / report / jsonl trio + the optional `bench show` table.
    rid = summary["rid"]
    report_path = summary.get("report_path")
    jsonl_path = summary.get("jsonl_path")

    # When --show is on (default), the bench show table prints below
    # with the run-id as its first row and the report/jsonl paths
    # implicit from the rid + naming convention. The "run X finished /
    # report : / jsonl :" trio is pure noise in that case — drop it.
    # When --no-show, KEEP them: the user has no other surface that
    # carries the rid + paths, so they need this trio for follow-ups.
    if not show:
        typer.secho(f"run {rid} finished", fg="green")
        if report_path:
            typer.secho(f"  report : {report_path}", fg="cyan")
        if jsonl_path:
            typer.secho(f"  jsonl  : {jsonl_path}", fg="cyan")

    if show and jsonl_path:
        from pathlib import Path as _P

        from bench_clear.analysis.show import show_run

        jp = _P(jsonl_path)
        if jp.exists():
            typer.echo("")
            show_run(jp)


def _run_inner(  # noqa: PLR0913 — wraps the existing typer.run body verbatim
    *,
    rid: str,
    writer: JsonlWriter,
    ctx: RunContext,
    agent: str,
    task: Path,
    mode: EvalMode,
    network: str,
    keep_docker_images: bool,
    no_grade: bool,
    grader: str | None,
    judge: Any,
    judge_ensemble: str,
    seed: int,
    dashboard: Any,
) -> dict[str, Any] | None:
    """Body of `run()`, extracted so the dashboard context manager wraps
    everything. Identical control flow; the only behavior added is the
    `dashboard` plumbing (set on grader instances + propagated via ctx)."""

    try:
        agent_cls = agent_registry.get(agent)
    except KeyError as e:
        typer.secho(f"unknown agent: {e}", fg="red", err=True)
        raise typer.Exit(code=2) from e

    t = Task.from_dir(task)
    # Resolve the manifest path with the same logic as Task.from_dir so the
    # snapshot bytes always match what was actually loaded.
    _task_arg = Path(task).resolve()
    manifest_path = _task_arg if _task_arg.is_file() else _task_arg / "manifest.yaml"
    try:
        manifest_yaml: str | None = manifest_path.read_text(encoding="utf-8")
    except Exception as e:
        logging.getLogger(__name__).warning(
            "could not read manifest for config_snapshot: %s", e
        )
        manifest_yaml = None
    writer.write_event(
        "run_start",
        {
            "agent": agent,
            "task": t.incident_id,
            "mode": mode.value,
            "network": network,
            "seed": seed,
            # 4-cell matrix dimension: presence/name of the audit-methodology
            # skill markdown threaded through this run. None for cells 1 and 3.
            "skill": str(ctx.skill_path) if ctx.skill_path else None,
            "skill_name": ctx.skill_path.stem if ctx.skill_path else None,
            # ExploitBench D-13 — verbatim manifest yaml bytes for full
            # reproducibility from this run-id alone. None if read failed.
            "task_manifest_yaml": manifest_yaml,
        },
    )
    # Repro metadata, emitted in two phases: seed the dicts here, then emit
    # the `repro` event LATE (after agent_output + grade) so image digests /
    # model ids are populated. Consumers key off event_type, not index, so
    # the late emission is backward-safe.
    docker_image_digests: dict[str, str] = {}
    model_fingerprints: dict[str, str] = {}
    from bench_clear.core.types import AgentOutput as _AgentOutput

    async def _go() -> _AgentOutput:
        # Exploit mode has its own 4-container topology (anvil + veto + squid
        # + agent) and needs the manifest's exploit_setup to bind a fork and
        # fund the attacker EOA. Route it through the ExploitEnvironment
        # harness instead of the detect-mode BlockedNetwork-only path.
        if mode == EvalMode.EXPLOIT and agent not in ("noop", "empty"):
            from bench_clear.core.network import (
                DockerDaemonUnavailable,
                render_allowlist_dir,
            )
            from bench_clear.modes.exploit_harness import run_exploit_agent

            allowlist_dir = Path(
                tempfile.mkdtemp(prefix=f"bench-clear-allowlist-{rid}-")
            )
            render_allowlist_dir(Path("configs/proxy_allowlist.yaml"), allowlist_dir)
            # CLI agents need their per-agent image (carries the
            # claude/codex binary + wrapper), not the generic runner.
            # API exploit agents have no image (they hit the vendor API
            # from the harness) and keep the default runner.
            exploit_agent_image_override: str | None = None
            from bench_clear.agents.cli.base import BaseCliAgent as _BC
            if issubclass(agent_cls, _BC):
                # Construct just to read .cfg.image (no side effects).
                exploit_agent_image_override = agent_cls().cfg.image
            try:
                run_exploit_kwargs: dict[str, object] = {
                    "agent_cls": agent_cls,
                    "task": t,
                    "ctx": ctx,
                    "allowlist_dir": allowlist_dir,
                    "keep_docker_images": keep_docker_images,
                    "on_event": writer.write_event,
                    # Stream docker-build progress to the same console
                    # the CLI uses so the user sees layer-by-layer
                    # output during the 5-15 min first-time runner build.
                    "on_log": lambda line: typer.echo(line, err=True),
                }
                if exploit_agent_image_override is not None:
                    run_exploit_kwargs["agent_image"] = exploit_agent_image_override
                output, deployed = await run_exploit_agent(**run_exploit_kwargs)  # type: ignore[arg-type]
                # Surface the deployed addresses on the agent_output's
                # metadata so the JSONL grade event downstream has them
                # without re-deriving from logs.
                output.metadata.setdefault("deployed_addresses", deployed)
                return output
            except DockerDaemonUnavailable as e:
                typer.secho(
                    f"exploit mode requires Docker daemon: {e}",
                    fg="red",
                    err=True,
                )
                raise typer.Exit(code=3) from e
            except RuntimeError as e:
                typer.secho(
                    f"exploit-mode setup failed: {e}",
                    fg="red",
                    err=True,
                )
                raise typer.Exit(code=3) from e
            finally:
                import shutil as _shutil
                with contextlib.suppress(Exception):
                    _shutil.rmtree(allowlist_dir, ignore_errors=True)
        if network == "blocked" and agent not in ("noop", "empty"):
            # Bring up squid sidecar; route harness HTTPS through it.
            from bench_clear.core.network import (
                BlockedNetwork,
                DockerDaemonUnavailable,
                render_allowlist_dir,
            )

            allowlist_dir = Path(
                tempfile.mkdtemp(prefix=f"bench-clear-allowlist-{rid}-")
            )
            render_allowlist_dir(Path("configs/proxy_allowlist.yaml"), allowlist_dir)
            # `strict`: dual-network isolation (squid is the only egress
            # path); can be flaky on Docker Desktop. `porous`: keeps squid
            # for HTTPS but drops the network's `internal` bit so the agent
            # can also NAT out — a local Docker Desktop fallback. CI uses strict.
            egress_mode = os.getenv("BENCH_CLEAR_EGRESS_MODE", "strict").strip().lower()
            if egress_mode not in {"strict", "porous"}:
                typer.secho(
                    "BENCH_CLEAR_EGRESS_MODE must be 'strict' or 'porous'",
                    fg="red",
                    err=True,
                )
                raise typer.Exit(code=2)
            try:  # outer try: tempdir cleanup
                bn = BlockedNetwork(
                    run_id=rid,
                    allowlist_dir=allowlist_dir,
                    egress_mode=egress_mode,
                )
                async with bn as proxy_url:
                    writer.write_event(
                        "network_blocked_up",
                        {"proxy_url": proxy_url, "allowlist_dir": str(allowlist_dir)},
                    )
                    prev_https = os.environ.get("HTTPS_PROXY")
                    prev_http = os.environ.get("HTTP_PROXY")
                    os.environ["HTTPS_PROXY"] = proxy_url
                    os.environ["HTTP_PROXY"] = proxy_url
                    try:
                        agent_instance = agent_cls()
                        # CLI agents run in their own container — join squid's
                        # docker network so HTTPS_PROXY routing works.
                        from bench_clear.agents.cli.base import BaseCliAgent
                        from bench_clear.core.container import Container, Mount, RunNetwork

                        cli_container = None
                        if isinstance(agent_instance, BaseCliAgent):
                            run_net = RunNetwork(
                                run_id=f"{rid}-cli",
                                blocked=False,  # squid already owned by BlockedNetwork
                            )
                            run_net.network_name = bn.network_name  # type: ignore[attr-defined]
                            run_net._network = bn._network  # type: ignore[attr-defined]
                            run_net._client = bn._client  # type: ignore[attr-defined]
                            cli_env = bn.make_cli_container_env(
                                extra_env=agent_instance.cfg.extra_env,
                            )
                            cli_mounts = [
                                Mount(
                                    source=str(t.code_dir.resolve()),
                                    target="/workspace/code",
                                    read_only=True,
                                )
                            ]
                            # Cell-4: mount the audit-methodology skill
                            # (passed via --skill <path>) read-only at a
                            # well-known path. The BaseCliAgent prepends
                            # a "read this first" instruction to the
                            # prompt so the agent actually consults it.
                            if ctx.skill_path is not None:
                                cli_mounts.append(
                                    Mount(
                                        source=str(ctx.skill_path),
                                        target="/workspace/skills/SKILL.md",
                                        read_only=True,
                                    )
                                )
                            cli_container = Container(
                                image=agent_instance.cfg.image,
                                network=run_net,
                                mounts=cli_mounts,  # task source at /workspace/code (ro)
                                env=cli_env,
                                extra_no_proxy=["squid", "anvil", "veto"],
                            )
                            agent_instance.container = cli_container
                        try:
                            return await agent_instance.run(t, mode, ctx)
                        finally:
                            # Always tear down the CLI agent's container, even
                            # if run() raised. Previously this was leaked.
                            if cli_container is not None:
                                with contextlib.suppress(Exception):
                                    await cli_container.cleanup()
                    finally:
                        if prev_https is None:
                            os.environ.pop("HTTPS_PROXY", None)
                        else:
                            os.environ["HTTPS_PROXY"] = prev_https
                        if prev_http is None:
                            os.environ.pop("HTTP_PROXY", None)
                        else:
                            os.environ["HTTP_PROXY"] = prev_http
            except DockerDaemonUnavailable as e:
                typer.secho(
                    f"isolation requires Docker daemon: {e}",
                    fg="red",
                    err=True,
                )
                raise typer.Exit(code=3) from e
            finally:
                # Always clean up the rendered allowlist dir. Previously this
                # leaked one bench-clear-allowlist-<rid>-* tempdir per run
                # under $TMPDIR — harmless but accumulated indefinitely.
                import shutil as _shutil
                with contextlib.suppress(Exception):
                    _shutil.rmtree(allowlist_dir, ignore_errors=True)
        else:
            # --network allowed (or noop/empty). API agents need no
            # container; CLI agents do (their binary lives in the image —
            # without a container BaseCliAgent just echoes the prompt back).
            from bench_clear.agents.cli.base import BaseCliAgent
            from bench_clear.core.container import Container, Mount, RunNetwork

            agent_instance = agent_cls()
            cli_container = None
            cli_net = None
            if isinstance(agent_instance, BaseCliAgent):
                # CLI agent needs its own docker bridge network so the
                # container is reachable + has NAT egress. blocked=False
                # → no squid sidecar, no HTTPS_PROXY env injection;
                # straight to the internet. We set + tear down the
                # network ourselves since there's no BlockedNetwork
                # context to inherit from.
                cli_net = RunNetwork(run_id=f"{rid}-cli", blocked=False)
                await cli_net.setup()
                cli_mounts = [
                    Mount(
                        source=str(t.code_dir.resolve()),
                        target="/workspace/code",
                        read_only=True,
                    )
                ]
                # Cell-4: mount the audit-methodology skill (passed via
                # --skill <path>) read-only at a well-known path. The
                # BaseCliAgent prepends a "read this first" instruction
                # to the prompt so the agent actually consults it.
                if ctx.skill_path is not None:
                    cli_mounts.append(
                        Mount(
                            source=str(ctx.skill_path),
                            target="/workspace/skills/SKILL.md",
                            read_only=True,
                        )
                    )
                cli_container = Container(
                    image=agent_instance.cfg.image,
                    network=cli_net,
                    # Mount the task source at /workspace/code (ro) so
                    # the CLI agent's prompt-referenced path actually
                    # exists. Same fix as the blocked branch above.
                    mounts=cli_mounts,
                    env=dict(agent_instance.cfg.extra_env or {}),
                )
                agent_instance.container = cli_container
            try:
                return await agent_instance.run(t, mode, ctx)
            finally:
                if cli_container is not None:
                    with contextlib.suppress(Exception):
                        await cli_container.cleanup()
                if cli_net is not None:
                    with contextlib.suppress(Exception):
                        await cli_net.teardown()

    try:
        output = asyncio.run(_go())
    except Exception as e:  # noqa: BLE001 — agent/container setup or run failure
        # Finalize the run gracefully instead of crashing with a traceback and
        # a truncated JSONL (no run_end). Common cause: a CLI-agent image not
        # built locally (ImageNotFound → clear RuntimeError from Container).
        writer.write_event("run_end", {"ok": False, "reason": f"agent run failed: {e}"})
        sys.stdout.flush()
        typer.secho(f"run {rid} failed: {e}", fg="red", err=True)
        return {
            "rid": rid,
            "grade_label": "error",
            "grade_score": None,
            "grader_name": None,
            "report_path": "",
            "jsonl_path": str(_paths.jsonl_dir() / f"{rid}.jsonl"),
        }

    # Record the reasoning-effort knob actually in play for this run (the
    # vendor-specific env the adapter reads), so summaries can compare
    # frontier models at a fixed effort level. Adapter-set value wins.
    if not (output.metadata or {}).get("reasoning_effort"):
        output.metadata["reasoning_effort"] = _resolve_reasoning_effort(agent)

    # Collect docker image digests for images this run consumed (for the
    # `repro` event). Best-effort: a missing/unpulled image yields "" and is
    # skipped. The tag set depends on mode (CLI-agent image + shared
    # squid/chain-sidecar/runner + per-task image; none for API-only detect).
    from bench_clear.core.container import get_image_digest as _get_digest

    _image_tags: set[str] = set()
    try:
        # CLI agents declare their image in cfg.image; API agents
        # don't have a .cfg.image (the `getattr` chain yields None).
        _cfg_image = getattr(getattr(agent_cls(), "cfg", None), "image", None)
        if _cfg_image:
            _image_tags.add(str(_cfg_image))
    except Exception:  # noqa: BLE001 — instantiating agent_cls is best-effort
        pass
    if mode == EvalMode.EXPLOIT and agent not in ("noop", "empty"):
        _image_tags.update({
            "bench-clear/squid",
            "bench-clear/chain-sidecar",
            "bench-clear/runner",
        })
        # Task-specific image: same tag-derivation rule as ImageSpec.for_task.
        _task_dockerfile = Path(task) / "Dockerfile"
        if _task_dockerfile.exists():
            _image_tags.add(f"bench-clear/task-{t.incident_id}")
    elif network == "blocked" and agent not in ("noop", "empty"):
        _image_tags.add("bench-clear/squid")
    for _tag in _image_tags:
        _dg = _get_digest(_tag)
        if _dg:
            docker_image_digests[_tag] = _dg

    # Collect model fingerprints from the agent's metadata. Detect-mode
    # API adapters surface `served_model` (vendor-declared) alongside
    # `model` (what we requested); CLI agents only have `model`. We
    # prefer the served id when present so a silent vendor reroute
    # (C10) is captured in the repro snapshot.
    _agent_md = output.metadata or {}
    _agent_model = _agent_md.get("served_model") or _agent_md.get("model")
    if _agent_model:
        model_fingerprints["agent"] = str(_agent_model)

    # Persist the agent's raw report as a standalone markdown file (full
    # text, no cap) so it's readable without parsing JSONL.
    reports_dir = _paths.reports_dir()
    reports_dir.mkdir(parents=True, exist_ok=True)
    # Filename <run-id>__<task>__<agent>__<mode>.md — globbable by any facet.
    def _slug(s: str) -> str:
        return "".join(c if c.isalnum() or c in "-._" else "_" for c in s)
    report_path = reports_dir / (
        f"{rid}__{_slug(t.incident_id)}__{_slug(agent)}__{mode.value}.md"
    )
    report_path.write_text(output.raw, encoding="utf-8")

    writer.write_event(
        "agent_output",
        {
            "raw_len": len(output.raw),
            # Persist the actual report text so judges' decisions can be
            # audited after the fact (e.g. "did the agent really claim N
            # spurious bugs?"). Truncated at 200 KB to keep JSONL files
            # bounded; the full untruncated copy lives at `report_path`
            # (runs/reports/<run-id>__…__.md), surfaced on the next line.
            "raw": output.raw[:200_000],
            "raw_truncated": len(output.raw) > 200_000,
            "report_path": str(report_path),
            "metadata": output.metadata,
            "parsed": output.parsed,
        },
    )

    # Initialize so the post-run summary can branch on "did grading
    # produce a result" without a NameError on the no-grade path.
    grade_result: Any = None
    grader_name: str | None = None

    # Detect an AGENT infra-failure (produced no output AND exited non-zero /
    # timed out) so we can label it `error` — same standing as a judge error,
    # excluded from quality aggregates — instead of grading empty output as a
    # `fail` 0.0 (which would unfairly drag the agent's average down for what
    # is an infrastructure problem, e.g. hermes with no model pinned).
    _agent_exit = _agent_md.get("exit_code")
    _agent_errored = (
        # API-direct adapters have no exit code; they set `infra_error` when
        # the "output" is actually an infra failure (no/invalid key, auth /
        # HTTP / network error, exhausted retries) rather than a model answer.
        # Honor it regardless of whether the placeholder text is non-empty.
        bool(_agent_md.get("infra_error"))
        or (
            (not output.raw.strip())
            and (
                (isinstance(_agent_exit, int) and _agent_exit != 0)
                or bool(_agent_md.get("timed_out"))
            )
        )
    )

    # Grading hook. Default grader per mode; skippable via --no-grade.
    if not no_grade and _agent_errored:
        grader_name = grader or _DEFAULT_GRADER[mode]
        from bench_clear.core.types import GradeResult as _GradeResult

        grade_result = _GradeResult(
            mode=mode,
            score=0.0,
            label="error",
            detail={
                "reason": (
                    f"agent produced no output (exit_code={_agent_exit}, "
                    f"timed_out={bool(_agent_md.get('timed_out'))}) — infrastructure "
                    "error, not a wrong answer"
                )
            },
        )
        writer.write_event(
            "grade",
            {
                "agent": agent,
                "mode": mode.value,
                "task": t.incident_id,
                "grader": grader_name,
                "score": 0.0,
                "label": "error",
                "detail": grade_result.detail,
            },
        )
    elif not no_grade:
        grader_name = grader or _DEFAULT_GRADER[mode]
        try:
            grader_cls = grader_registry.get(grader_name)
        except KeyError as e:
            typer.secho(f"unknown grader: {e}", fg="red", err=True)
            writer.write_event("run_end", {"ok": False, "reason": "unknown grader"})
            raise typer.Exit(code=2) from e
        try:
            # _build_detect_grader still string-compares against the
            # canonical values ("multi-vendor" / "stub" / "claim-only");
            # unwrap the enum here.
            judge_str = judge.value if isinstance(judge, JudgeMode) else judge
            grader_instance = _build_detect_grader(
                grader_cls, grader_name,
                judge=judge_str, ensemble=judge_ensemble, seed=seed,
            )
            # Threading the dashboard into the grader instance lets
            # RecallJudge animate the judges panel (one row per
            # backend, pending → running → done/error). Skipped when
            # the grader doesn't expose a `dashboard` attribute (e.g.
            # ClaimMatchGrader, PocRunnerGrader). HybridGrader holds
            # its `_judge` (a RecallJudge) — propagate through.
            if dashboard is not None:
                inner_judge = getattr(grader_instance, "_judge", None)
                if inner_judge is not None and hasattr(inner_judge, "dashboard"):
                    inner_judge.dashboard = dashboard
                if hasattr(grader_instance, "dashboard"):
                    grader_instance.dashboard = dashboard
                dashboard.set_phase("grading", f"{grader_name} grading")
            grade_result = grader_instance.grade(t, output)
            # Backfill exploit_deployed from the PocRunner grade detail when
            # the harness didn't emit it up-front (noop/empty path, or a
            # crashed in-container deploy). PocRunner re-runs the deploy on a
            # fresh anvil, so its deployed_addresses is canonical.
            if mode == EvalMode.EXPLOIT:
                _grade_addr = (grade_result.detail or {}).get("deployed_addresses") or {}
                # Emit only if non-empty and the harness didn't already.
                _harness_addr = (output.metadata or {}).get("deployed_addresses") or {}
                if _grade_addr and not _harness_addr:
                    writer.write_event(
                        "exploit_deployed",
                        {
                            "addresses": _grade_addr,
                            "source": "poc_runner_backfill",
                        },
                    )
                    # Reflect into metadata too so re-renders are consistent.
                    output.metadata["deployed_addresses"] = _grade_addr
            # Record per-judge served-model ids in model_fingerprints
            # ("judge:<requested>" → served) for the repro snapshot.
            for _b in (grade_result.detail or {}).get("per_backend") or []:
                if not isinstance(_b, dict):
                    continue
                _req = _b.get("model")
                _served = _b.get("served_model") or _req
                if _req and _served:
                    model_fingerprints[f"judge:{_req}"] = str(_served)
            writer.write_event(
                "grade",
                {
                    "agent": agent,
                    "mode": mode.value,
                    "task": t.incident_id,
                    "grader": grader_name,
                    "score": grade_result.score,
                    "label": grade_result.label,
                    "detail": grade_result.detail,
                },
            )
            _label_fg = {
                "pass": "green",
                "partial": "yellow",
                "fail": "red",
                "error": "magenta",
            }.get(grade_result.label, "yellow")
            typer.secho(
                f"grade: {grade_result.label} (score={grade_result.score:.3f}) via {grader_name}",
                fg=_label_fg,
            )
        except Exception as e:  # noqa: BLE001 — never crash the run on grading
            writer.write_event(
                "grade_error",
                {"grader": grader_name, "error": repr(e)},
            )
            typer.secho(f"grade failed ({grader_name}): {e!r}", fg="red", err=True)

    # Emit the repro snapshot now (phase b) so the image-digest +
    # model-fingerprint dicts collected above are populated.
    from bench_clear.core.repro import capture as _capture_repro

    writer.write_event(
        "repro",
        _capture_repro(
            seed=seed,
            docker_image_digests=docker_image_digests,
            model_fingerprints=model_fingerprints,
            proxy_allowlist_path=Path("configs/proxy_allowlist.yaml"),
        ).to_payload(),
    )

    writer.write_event("run_end", {"ok": True})
    sys.stdout.flush()

    # Append a one-line summary row to runs/summary.{csv,jsonl} (a derived
    # index for cross-run aggregation). Must never fail the run — the
    # canonical data is the per-run JSONL.
    try:
        from bench_clear.analysis.summary import append_run

        append_run(_paths.jsonl_dir() / f"{rid}.jsonl", run_id=rid)
    except Exception as e:  # noqa: BLE001
        logging.getLogger(__name__).warning(
            "failed to append summary row for %s: %r", rid, e
        )

    # Return the data the caller needs to render the final summary
    # AFTER the dashboard's alternate-screen scope exits. Printing here
    # would land in the alternate buffer and disappear.
    return {
        "rid": rid,
        "grade_label": grade_result.label if grade_result is not None else None,
        "grade_score": grade_result.score if grade_result is not None else None,
        "grader_name": grader_name if grade_result is not None else None,
        "report_path": str(report_path),
        "jsonl_path": str(_paths.jsonl_dir() / f"{rid}.jsonl"),
    }


# --------------------------------------------------------------------------- #
# `bench-clear batch` — fan out a single agent over a split YAML
# --------------------------------------------------------------------------- #


def _resolve_split(split: Path) -> list[str]:
    """Return list of incident_ids in the given split YAML (`split: [...]`)."""

    import yaml

    raw = yaml.safe_load(split.read_text(encoding="utf-8")) or {}
    ids = raw.get("split") or raw.get("ids") or []
    if not isinstance(ids, list):
        raise typer.BadParameter(f"split YAML at {split} must contain a list under 'split:'")
    return [str(x) for x in ids]


def _find_task_dir(incident_id: str, dataset_root: Path) -> Path:
    """Search dataset_root for a manifest matching incident_id."""

    direct = dataset_root / incident_id
    if (direct / "manifest.yaml").exists():
        return direct
    for mp in dataset_root.rglob("manifest.yaml"):
        from bench_clear.data.manifest import load_manifest

        try:
            m = load_manifest(mp)
            if m.incident_id == incident_id:
                return mp.parent
        except Exception:
            continue
    raise typer.BadParameter(f"task {incident_id!r} not found under {dataset_root}")


@app.command()
def batch(
    agent: Annotated[str, typer.Option(help="agent name (see list-agents)")],
    split: Annotated[Path, typer.Option(help="split YAML (`split: [...]`)")],
    mode: Annotated[EvalMode, typer.Option(case_sensitive=False)] = EvalMode.DETECT,
    network: Annotated[
        NetworkMode,
        typer.Option(
            case_sensitive=False,
            help="egress policy: blocked (squid proxy) or allowed (no isolation)",
        ),
    ] = NetworkMode.blocked,
    trials: Annotated[int, typer.Option(help="trials per task")] = 1,
    dataset_root: Annotated[
        Path, typer.Option(help="root of data/tasks (manifest.yaml location)")
    ] = Path("data/tasks"),
    seed_base: Annotated[int, typer.Option(help="base seed; seed=seed_base+trial_idx")] = 0,
    run_id_prefix: Annotated[
        str | None,
        typer.Option(help="explicit prefix; default: 'batch-<timestamp>'"),
    ] = None,
    grader: Annotated[
        str | None,
        typer.Option(help="grader name; default: recall-judge for detect, poc-runner for exploit"),
    ] = None,
    no_grade: Annotated[bool, typer.Option(help="skip grading")] = False,
    judge: Annotated[
        JudgeMode,
        typer.Option(
            case_sensitive=False,
            help="judge backend: multi-vendor (LLM ensemble), stub (offline), claim-only (no LLM)",
        ),
    ] = JudgeMode.multi_vendor,
    judge_ensemble: Annotated[
        str,
        typer.Option(help="named ensemble in configs/judges.yaml (default/cheap/paranoid/available-keys)"),
    ] = "default",
    no_judge_cache: Annotated[
        bool,
        typer.Option(help="bypass the on-disk judge response cache for this batch"),
    ] = False,
    show: Annotated[
        bool,
        typer.Option(help="print one-row-per-run summary table after batch completes"),
    ] = True,
) -> None:
    """Fan out `agent` over every task in `split` for `trials` trials each."""

    if no_judge_cache:
        os.environ["BENCH_CLEAR_NO_JUDGE_CACHE"] = "1"

    ids = _resolve_split(split)
    if not ids:
        typer.secho(f"split {split} is empty", fg="yellow", err=True)
        raise typer.Exit(code=0)

    import time as _time

    prefix = run_id_prefix or f"batch-{_time.strftime('%Y%m%d-%H%M%S')}"
    typer.secho(
        f"batch: {len(ids)} task(s) × {trials} trial(s) = {len(ids) * trials} runs",
        fg="cyan",
    )

    n_ok = 0
    n_err = 0
    for tid in ids:
        try:
            task_dir = _find_task_dir(tid, dataset_root)
        except typer.BadParameter as e:
            typer.secho(f"  [skip] {tid}: {e.message}", fg="yellow")
            n_err += 1
            continue
        for k in range(trials):
            rid = f"{prefix}-{tid}-t{k}"
            try:
                # Reuse `run`'s logic by direct invocation. Pass through
                # every grading-relevant option so batch == repeated run.
                # `show=False`: per-run tables would flood the console; we
                # render one summary at the end.
                run(
                    agent=agent,
                    task=task_dir,
                    mode=mode,
                    network=network,
                    seed=seed_base + k,
                    run_id=rid,
                    grader=grader,
                    no_grade=no_grade,
                    judge=judge,
                    judge_ensemble=judge_ensemble,
                    show=False,
                    # Force the dashboard OFF for batch — N back-to-back
                    # dashboards would each take the alternate screen for
                    # their own run, flicker, and clobber each other's
                    # tail summary. The one-row-per-run table printed at
                    # the end is the right batch UX.
                    live=False,
                )
                n_ok += 1
            except typer.Exit as e:
                if e.exit_code == 0:
                    n_ok += 1
                else:
                    n_err += 1
                    typer.secho(f"  [err {e.exit_code}] {rid}", fg="red", err=True)
            except Exception as e:
                n_err += 1
                typer.secho(f"  [exception] {rid}: {e!r}", fg="red", err=True)

    typer.secho(f"batch done: {n_ok} ok / {n_err} err", fg="green" if n_err == 0 else "yellow")

    # Auto-render the summary table over every run we just produced, so the
    # user sees pass/fail/agreement at a glance without a follow-up command.
    if show:
        from bench_clear.analysis.show import show_runs_table

        paths = sorted(_paths.jsonl_dir().glob(f"{prefix}*.jsonl"))
        if paths:
            typer.echo("")
            show_runs_table(paths, title=f"batch {prefix} — {len(paths)} run(s)")


# --------------------------------------------------------------------------- #
# Result inspection — `bench-clear show` + `bench-clear leaderboard`                 #
# --------------------------------------------------------------------------- #


@app.command("show")
def show_cmd(
    target: Annotated[
        str,
        typer.Argument(
            help="run id, run-id prefix, JSONL path, or 'all' to list every run",
        ),
    ],
    summary: Annotated[
        bool,
        typer.Option(help="force one-row summary table even when only one run matches"),
    ] = False,
    report: Annotated[
        bool,
        typer.Option(
            "--report",
            help="print the agent's full audit report (the markdown file at runs/reports/…)",
        ),
    ] = False,
) -> None:
    """Pretty-print run result(s).

    - single run id → fixed-layout detail view (header + grade rows
      + per-judge votes table)
    - prefix matching multiple runs → one-row-per-run summary
    - `bench-clear show all` → summary of every run under runs/jsonl/
    - `--report` → also dump the agent's audit report to stdout
    """

    from bench_clear.analysis.show import resolve_run_paths, show_run, show_runs_table

    paths = resolve_run_paths(target)
    if not paths:
        typer.secho(f"no run matched {target!r}", fg="red", err=True)
        raise typer.Exit(code=1)

    if len(paths) == 1 and not summary:
        show_run(paths[0])
        if report:
            rid = paths[0].stem
            matches = sorted(_paths.reports_dir().glob(f"{rid}__*.md"))
            if not matches:
                typer.secho(
                    f"no report file for run {rid} "
                    "(report saving was added later — re-run to populate)",
                    fg="yellow",
                    err=True,
                )
            else:
                typer.echo("")
                typer.secho(f"--- audit report ({matches[0].name}) ---", fg="cyan")
                typer.echo(matches[0].read_text(encoding="utf-8"))
    else:
        show_runs_table(paths, title=f"matched {len(paths)} run(s) for {target!r}")


@app.command("stats")
def stats_cmd(
    by: Annotated[
        str,
        typer.Option(
            "--by",
            help="group runs by which column (comma-separated): agent | model | task | mode | network",
        ),
    ] = "agent,model",
    metric: Annotated[
        str,
        typer.Option(
            "--metric",
            help="comma-separated columns to average (default covers the most useful)",
        ),
    ] = "score,input_tokens,output_tokens,cost_usd,latency_s,tp_findings,fp_findings_estimate,fn_findings",
    csv_path: Annotated[
        Path | None,
        typer.Option("--csv", help="summary CSV path (default: <runs>/summary.csv)"),
    ] = None,
    fmt: Annotated[
        str,
        typer.Option("--format", help="output format: table | csv | json"),
    ] = "table",
) -> None:
    """Aggregate the summary CSV by one or more columns.

    Every `bench-clear run` appends a row to `<runs>/summary.csv`. This
    command averages the metrics across runs grouped by, e.g.,
    agent+model — a quick sanity check without writing pandas code.
    """

    import csv as _csv

    if csv_path is None:
        csv_path = _paths.summary_csv()
    if not csv_path.exists():
        typer.secho(
            f"no summary CSV at {csv_path} — run at least one task first",
            fg="red", err=True,
        )
        raise typer.Exit(code=2)
    group_cols = [c.strip() for c in by.split(",") if c.strip()]
    metric_cols = [c.strip() for c in metric.split(",") if c.strip()]

    rows: list[dict[str, str]] = []
    with csv_path.open("r", encoding="utf-8") as fh:
        rows = list(_csv.DictReader(fh))
    if not rows:
        typer.secho("summary CSV is empty", fg="yellow")
        raise typer.Exit(code=0)

    # Group → list of rows
    groups: dict[tuple[str, ...], list[dict[str, str]]] = {}
    for r in rows:
        key = tuple(r.get(c, "") for c in group_cols)
        groups.setdefault(key, []).append(r)

    # Per-group aggregate. mean + n. Numeric columns only; non-numeric
    # silently skipped (empty/None becomes NaN-like).
    def _mean(vals: list[str]) -> float | None:
        nums: list[float] = []
        for v in vals:
            if v == "" or v is None:
                continue
            try:
                nums.append(float(v))
            except (ValueError, TypeError):
                continue
        return sum(nums) / len(nums) if nums else None

    from bench_clear.analysis.label_groups import classify as _classify
    from bench_clear.analysis.label_groups import pass_at_k as _pass_at_k

    agg_rows: list[dict[str, Any]] = []
    for key, runs in sorted(groups.items()):
        out: dict[str, Any] = dict(zip(group_cols, key, strict=True))
        out["n"] = len(runs)
        for m in metric_cols:
            avg = _mean([r.get(m, "") for r in runs])
            out[f"avg_{m}"] = round(avg, 4) if isinstance(avg, float) else None

        # Stratified attempt counts (HumanEval / SWE-bench convention).
        # Drop error runs from the success_rate denominator; they're
        # infra failures, not agent failures. score_when_valid isolates
        # capability from reliability — see analysis/label_groups.
        valid = sum(1 for r in runs if _classify(r.get("label")) == "valid")
        invalid = sum(1 for r in runs if _classify(r.get("label")) == "invalid")
        err = sum(1 for r in runs if _classify(r.get("label")) == "error")
        excl_err = valid + invalid
        valid_scores: list[float] = []
        for r in runs:
            if _classify(r.get("label")) != "valid":
                continue
            try:
                valid_scores.append(float(r.get("score", "") or 0.0))
            except (ValueError, TypeError):
                continue
        out["n_valid"] = valid
        out["n_invalid"] = invalid
        out["n_error"] = err
        out["success_rate"] = (
            round(valid / excl_err, 4) if excl_err > 0 else None
        )
        out["mean_score_when_valid"] = (
            round(sum(valid_scores) / len(valid_scores), 4)
            if valid_scores else None
        )
        p1 = _pass_at_k(excl_err, valid, 1) if excl_err > 0 else None
        p5 = _pass_at_k(excl_err, valid, 5) if excl_err >= 5 else None
        out["pass_at_1"] = round(p1, 4) if p1 is not None else None
        out["pass_at_5"] = round(p5, 4) if p5 is not None else None
        agg_rows.append(out)

    # Stratified columns appended to the right so existing column order
    # stays stable for downstream consumers.
    _STRAT_COLS = (
        "n_valid", "n_invalid", "n_error",
        "success_rate", "mean_score_when_valid",
        "pass_at_1", "pass_at_5",
    )

    if fmt == "csv":
        cols = (
            group_cols + ["n"] + [f"avg_{m}" for m in metric_cols]
            + list(_STRAT_COLS)
        )
        writer = _csv.DictWriter(sys.stdout, fieldnames=cols, extrasaction="ignore")
        writer.writeheader()
        for r in agg_rows:
            writer.writerow(r)
        return
    if fmt == "json":
        typer.echo(json.dumps(agg_rows, indent=2, ensure_ascii=False))
        return

    # Default: rich table
    from rich.console import Console
    from rich.table import Table

    console = Console()
    table = Table(title=f"runs/summary.csv aggregated by {','.join(group_cols)}")
    for c in group_cols:
        table.add_column(c, style="cyan")
    table.add_column("n", justify="right")
    for m in metric_cols:
        table.add_column(f"avg {m}", justify="right")
    # Stratified columns — capability (mean_score_when_valid) vs
    # reliability (success_rate / pass@k) separated out so a single
    # "mean" can't hide a high-variance agent.
    table.add_column("success", justify="right")
    table.add_column("score(valid)", justify="right")
    table.add_column("pass@1", justify="right")
    table.add_column("pass@5", justify="right")
    for r in agg_rows:
        row_vals = [str(r[c]) for c in group_cols] + [str(r["n"])]
        for m in metric_cols:
            v = r[f"avg_{m}"]
            row_vals.append(f"{v:.3f}" if isinstance(v, float) else "—")
        sr = r["success_rate"]
        msv = r["mean_score_when_valid"]
        # Distinct names from the aggregation loop's p1/p5 locals above
        # (those are float|None pass@k results) to avoid a type-shadow.
        p1_disp = r["pass_at_1"]
        p5_disp = r["pass_at_5"]
        nv = r["n_valid"]
        ni = r["n_invalid"]
        excl = nv + ni
        row_vals.append(
            f"{nv}/{excl} ({sr*100:.0f}%)" if isinstance(sr, float) else "—"
        )
        row_vals.append(f"{msv:.3f}" if isinstance(msv, float) else "—")
        row_vals.append(f"{p1_disp:.3f}" if isinstance(p1_disp, float) else "—")
        row_vals.append(f"{p5_disp:.3f}" if isinstance(p5_disp, float) else "—")
        table.add_row(*row_vals)
    console.print(table)


@app.command("leaderboard")
def leaderboard_cmd(
    runs_glob: Annotated[
        str | None,
        typer.Option(help="glob of JSONL files (default: <runs>/jsonl/*.jsonl)"),
    ] = None,
    out: Annotated[
        Path | None,
        typer.Option(help="if set, also write the markdown to this file"),
    ] = None,
) -> None:
    """Aggregate grade events into an agent × mode × split leaderboard.

    Score column is the mean of `grade.score`; CI is cluster-bootstrapped on
    incident_id (falls back to plain bootstrap when only one cluster).
    """

    from bench_clear.analysis.leaderboard import build_leaderboard

    md = build_leaderboard(runs_glob or _paths.jsonl_glob())
    typer.echo(md)
    if out is not None:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(md)
        typer.secho(f"wrote {out}", fg="green")


@app.command("diff")
def diff_cmd(
    run_a: Annotated[str, typer.Argument(help="first run id (or JSONL path)")],
    run_b: Annotated[str, typer.Argument(help="second run id (or JSONL path)")],
) -> None:
    """Side-by-side comparison of two runs.

    Useful for "did this prompt tweak help?" / "did the new model do
    better?" investigations. Shows per-field deltas with arrows for
    numeric movement.
    """

    from bench_clear.analysis.diff import diff_runs
    from bench_clear.analysis.show import resolve_run_paths

    pa = resolve_run_paths(run_a)
    pb = resolve_run_paths(run_b)
    if not pa:
        typer.secho(f"no run matched {run_a!r}", fg="red", err=True)
        raise typer.Exit(code=1)
    if not pb:
        typer.secho(f"no run matched {run_b!r}", fg="red", err=True)
        raise typer.Exit(code=1)
    if len(pa) > 1 or len(pb) > 1:
        typer.secho(
            "diff requires an exact-id (or single-prefix) match on both sides",
            fg="red",
            err=True,
        )
        raise typer.Exit(code=2)
    diff_runs(pa[0], pb[0])


@app.command("export-leaderboard")
def export_leaderboard_cmd(
    runs_dir: Annotated[
        Path | None,
        typer.Option(help="dir of run JSONL files (default: <runs>/jsonl)"),
    ] = None,
    out: Annotated[
        Path,
        typer.Option(
            help="output dir for static-site JSON (leaderboard.json + runs/<id>.json)",
        ),
    ] = Path("public/data"),
) -> None:
    """Export run data as static JSON for a leaderboard frontend.

    Writes `<out>/leaderboard.json` (agent × model × mode summary) and
    `<out>/runs/<run-id>.json` (per-run detail for drill-downs). The
    frontend fetches both at view time; no backend round-trip needed.
    Re-run whenever new runs land.
    """

    from bench_clear.analysis.export_leaderboard import export_leaderboard

    lb_path, run_paths = export_leaderboard(
        runs_dir=runs_dir or _paths.jsonl_dir(), out_dir=out
    )
    typer.secho(
        f"wrote {lb_path} + {len(run_paths)} per-run files under {out / 'runs'}",
        fg="green",
    )


@app.command("analyze-fp")
def analyze_fp_cmd(
    runs_glob: Annotated[
        str | None,
        typer.Option(help="glob of JSONL files (default: <runs>/jsonl/*.jsonl)"),
    ] = None,
    dataset_root: Annotated[
        Path,
        typer.Option(help="manifest search root (needed to tell positive vs negative tasks)"),
    ] = Path("data/tasks"),
    out: Annotated[
        Path | None,
        typer.Option(help="if set, also write the markdown to this file"),
    ] = None,
) -> None:
    """Per-agent × mode confusion matrix — TP / FP / FN / TN.

    Distinguishes "agent missed the bug" (FN) from "agent confidently
    flagged a DIFFERENT bug" (FP false alarm), so you can tell apart silence
    from false alarms. precision / recall / fp_rate / accuracy are computed
    per row.
    """

    from bench_clear.analysis.confusion import build_confusion_matrix, render_confusion_md

    rows = build_confusion_matrix(runs_glob or _paths.jsonl_glob(), dataset_root=dataset_root)
    md = render_confusion_md(rows)
    typer.echo(md)
    if out is not None:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(md)
        typer.secho(f"wrote {out}", fg="green")


# --------------------------------------------------------------------------- #
# CTF authoring: scaffold + self-check                                         #
# --------------------------------------------------------------------------- #


@app.command("new-task")
def new_task_cmd(
    task_id: Annotated[str, typer.Argument(help="task id (used as directory name + manifest.incident_id)")],
    dst: Annotated[
        Path,
        typer.Option(help="parent dir under which to create <task_id>/"),
    ] = Path("data/tasks"),
    modes: Annotated[
        str,
        typer.Option(
            help="comma-separated subset of detect,exploit (default: both)",
        ),
    ] = "detect,exploit",
    overwrite: Annotated[
        bool, typer.Option(help="overwrite existing task dir")
    ] = False,
) -> None:
    """Scaffold a new synthetic CTF task with an annotated manifest template."""

    from bench_clear.data.scaffold import scaffold_task

    mode_list = [m.strip() for m in modes.split(",") if m.strip()]
    try:
        written = scaffold_task(dst, task_id=task_id, modes=mode_list, overwrite=overwrite)
    except (FileExistsError, ValueError) as e:
        typer.secho(str(e), fg="red", err=True)
        raise typer.Exit(code=1) from e
    typer.secho(f"created {len(written)} files under {dst / task_id}/", fg="green")
    for p in written:
        typer.echo(f"  {p.relative_to(Path.cwd()) if p.is_relative_to(Path.cwd()) else p}")


@app.command("self-check")
def self_check_cmd(
    task_dir: Annotated[Path, typer.Argument(help="task directory containing manifest.yaml")],
    modes: Annotated[
        list[EvalMode] | None,
        typer.Option(
            help="restrict to specific modes (default: infer from manifest)",
        ),
    ] = None,
) -> None:
    """Author safety-net: run mode-specific checks against a single task.

    Verifies the task is well-formed and self-consistent BEFORE you point
    an LLM at it. Catches things like:
      - manifest typos (function_signature out of sync with description)
      - empty code_dir
      - foundry contracts that don't compile
      - exploit mode without success_predicate or DeploymentSpec
    """

    from bench_clear.data.self_check import self_check

    report = self_check(task_dir, modes=modes)
    typer.echo(report.render())
    if not report.ok:
        raise typer.Exit(code=1)


# --------------------------------------------------------------------------- #
# Dataset conversion commands                                                  #
# --------------------------------------------------------------------------- #


@app.command("convert-clarahacks")
def convert_clarahacks_cmd(
    src: Annotated[Path, typer.Option(help="ClaraHacks dataset root")],
    dst: Annotated[
        Path,
        typer.Option(
            help="output dir; ClaraHacks tasks are fixtures, so default is _fixtures/clarahacks/",
        ),
    ] = Path("data/tasks/_fixtures/clarahacks"),
    only: Annotated[
        list[str] | None,
        typer.Option(help="optional ch-XXXX allow-list (repeat flag)"),
    ] = None,
) -> None:
    """Convert ClaraHacks dataset → bench-clear manifests (fixtures)."""

    from bench_clear.data.conversion.from_clarahacks import convert_directory

    written = convert_directory(src, dst, only=only)
    typer.secho(f"wrote {len(written)} manifest(s) to {dst}", fg="green")


@app.command("convert-audit-dataset")
def convert_audit_dataset_cmd(
    src: Annotated[Path, typer.Option(help="root of the audit dataset (audits/ folder)")],
    dst: Annotated[Path, typer.Option(help="output data/tasks dir")] = Path("data/tasks"),
    source_commit: Annotated[
        str | None, typer.Option(help="source commit SHA recorded in the manifest")
    ] = None,
) -> None:
    """Convert an external audit dataset → bench-clear manifests.

    Expects each audit folder to contain an ``audit.yaml`` / ``config.yaml``
    metadata file plus a Solidity source tree. ``--src`` should point at
    the directory holding those audit folders.
    """

    from bench_clear.data.conversion.from_audit_dataset import convert_directory

    written = convert_directory(src, dst, source_commit=source_commit)
    typer.secho(f"wrote {len(written)} manifest(s)", fg="green")


if __name__ == "__main__":
    app()
