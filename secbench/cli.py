"""secbench Typer entry-point."""

from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import uuid
from pathlib import Path
from typing import Annotated

import typer

from secbench.agents import empty as _a_empty  # noqa: E402,F401

# Side-effect imports — populate agent + grader registries.
# Each must be on its own line so ruff's per-line noqa survives autofix.
from secbench.agents import noop as _a_noop  # noqa: E402,F401
from secbench.agents.api import claude_adapter as _a_claude_detect  # noqa: E402,F401
from secbench.agents.api import claude_exploit as _a_claude_exploit  # noqa: E402,F401
from secbench.agents.api import gemini_adapter as _a_gemini_detect  # noqa: E402,F401
from secbench.agents.api import openai_adapter as _a_openai_detect  # noqa: E402,F401
from secbench.agents.api import openai_exploit as _a_openai_exploit  # noqa: E402,F401
from secbench.agents.cli import claude_code as _a_claude_code  # noqa: E402,F401
from secbench.agents.cli import codex_cli as _a_codex_cli  # noqa: E402,F401
from secbench.agents.cli import opencode as _a_opencode  # noqa: E402,F401
from secbench.core.agent import agent_registry
from secbench.core.dotenv import load_dotenv
from secbench.core.grader import grader_registry
from secbench.core.storage import JsonlWriter
from secbench.core.task import Task
from secbench.core.types import EvalMode, RunContext
from secbench.modes import detect as _m_detect  # noqa: E402,F401
from secbench.modes import exploit as _m_exploit  # noqa: E402,F401
from secbench.skills.registry import UnknownSkillError, skill_registry

# Load .env so adapters can read API keys via os.getenv at call time.
load_dotenv()

app = typer.Typer(no_args_is_help=True, add_completion=False)

VERBOSE_OPT = typer.Option("--verbose", "-v", help="verbose output")


@app.callback()
def _main(verbose: Annotated[bool, VERBOSE_OPT] = False) -> None:
    """secbench — smart-contract security LLM benchmark."""
    if verbose:
        # set log level if/when we add logging
        pass


@app.command("validate-dataset")
def validate_dataset(path: Path) -> None:
    """Validate every manifest under <path>."""

    from secbench.data.validator import validate_dataset as _vd  # lazy to avoid optional deps

    bad = _vd(path)
    if bad:
        typer.secho(f"{len(bad)} invalid manifest(s):", fg=typer.colors.RED, err=True)
        for p, msg in bad:
            typer.echo(f"  {p}: {msg}", err=True)
        raise typer.Exit(code=1)
    typer.secho("ok", fg=typer.colors.GREEN)


@app.command("list-agents")
def list_agents() -> None:
    for name in agent_registry.list_names():
        typer.echo(name)


@app.command("list-graders")
def list_graders() -> None:
    for name in grader_registry.list_names():
        typer.echo(name)


@app.command("list-skills")
def list_skills() -> None:
    for name in skill_registry.list_names():
        typer.echo(name)


@app.command()
def run(
    agent: Annotated[str, typer.Option(help="agent name (see list-agents)")],
    task: Annotated[Path, typer.Option(help="task directory or manifest path")],
    mode: Annotated[EvalMode, typer.Option(case_sensitive=False)] = EvalMode.DETECT,
    network: Annotated[str, typer.Option(help="blocked|allowed")] = "blocked",
    skills: Annotated[str, typer.Option(help="comma-separated skill names")] = "",
    seed: Annotated[int, typer.Option(help="random seed")] = 0,
    run_id: Annotated[
        str | None,
        typer.Option(help="explicit run id; default: uuid"),
    ] = None,
) -> None:
    """Run a single (agent, task, mode) trial."""

    if network not in ("blocked", "allowed"):
        typer.secho(f"network must be blocked|allowed, got {network!r}", fg="red", err=True)
        raise typer.Exit(code=2)

    skill_list = [s.strip() for s in skills.split(",") if s.strip()]
    # validate skill names early
    for s in skill_list:
        try:
            skill_registry.get(s)
        except UnknownSkillError as e:
            typer.secho(f"unknown skill: {e}", fg="red", err=True)
            raise typer.Exit(code=2) from e

    rid = run_id or uuid.uuid4().hex[:12]
    writer = JsonlWriter(rid)
    ctx = RunContext(
        run_id=rid,
        network_mode=network,  # type: ignore[arg-type]
        storage=writer,
        seed=seed,
        skills=skill_list,
    )

    try:
        agent_cls = agent_registry.get(agent)
    except KeyError as e:
        typer.secho(f"unknown agent: {e}", fg="red", err=True)
        raise typer.Exit(code=2) from e

    t = Task.from_dir(task)
    writer.write_event(
        "run_start",
        {
            "agent": agent,
            "task": t.incident_id,
            "mode": mode.value,
            "network": network,
            "skills": skill_list,
            "seed": seed,
        },
    )
    async def _go() -> object:
        if network == "blocked" and agent not in ("noop", "empty"):
            # Bring up squid sidecar; route harness HTTPS through it.
            from secbench.core.network import (
                BlockedNetwork,
                DockerDaemonUnavailable,
                render_allowlist_dir,
            )

            allowlist_dir = Path(
                tempfile.mkdtemp(prefix=f"secbench-allowlist-{rid}-")
            )
            render_allowlist_dir(Path("configs/proxy_allowlist.yaml"), allowlist_dir)
            try:
                async with BlockedNetwork(
                    run_id=rid, allowlist_dir=allowlist_dir
                ) as proxy_url:
                    writer.write_event(
                        "network_blocked_up",
                        {"proxy_url": proxy_url, "allowlist_dir": str(allowlist_dir)},
                    )
                    prev_https = os.environ.get("HTTPS_PROXY")
                    prev_http = os.environ.get("HTTP_PROXY")
                    os.environ["HTTPS_PROXY"] = proxy_url
                    os.environ["HTTP_PROXY"] = proxy_url
                    try:
                        return await agent_cls().run(t, mode, ctx)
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
        else:
            return await agent_cls().run(t, mode, ctx)

    output = asyncio.run(_go())
    writer.write_event(
        "agent_output",
        {"raw_len": len(output.raw), "metadata": output.metadata, "parsed": output.parsed},
    )
    writer.write_event("run_end", {"ok": True})
    typer.secho(f"run {rid} finished", fg="green")
    sys.stdout.flush()


if __name__ == "__main__":
    app()
