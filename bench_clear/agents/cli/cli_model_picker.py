"""Interactive model picker for CLI-scaffold agents (hermes / claude-code / codex-cli).

These container agents choose their LLM from an env var — HERMES_INFERENCE_MODEL,
ANTHROPIC_MODEL, CODEX_MODEL respectively. Setting it by hand on every run is
fiddly and easy to get wrong, so when a user runs `bench run --agent <one of
them>` interactively without the model pinned, we show a short menu of curated
presets (``configs/<agent>_models.yaml``) and set the env var for them.

The picker is a deliberate no-op unless ALL of these hold:
  * the agent has a picker spec (see ``_SPECS``);
  * its model env var is not already set (explicit env / scripts win);
  * both stdin and stdout are TTYs (never fires in CI / pipes / non-TTY batch).

Within a process we prompt at most once per agent (``_prompted``), so a
``batch`` run asks on the first trial only and reuses the choice afterwards —
this also covers the "vendor default" case where the chosen preset leaves the
env var unset.

Adding/changing models is a YAML-only edit (``configs/<agent>_models.yaml``);
adding a whole new pickable agent is one line in ``_SPECS``.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import typer
import yaml


@dataclass(slots=True)
class CliModelPreset:
    label: str
    model: str  # value for the agent's model env var; "" = leave unset (vendor default)
    requires_key: tuple[str, ...] = ()  # auth is satisfied if ANY one of these is set


@dataclass(slots=True)
class PickerSpec:
    agent: str
    env_var: str
    presets_path: Path


# Which CLI agents get a picker, and the env var + preset file each uses.
_SPECS: dict[str, PickerSpec] = {
    "hermes": PickerSpec("hermes", "HERMES_INFERENCE_MODEL", Path("configs/hermes_models.yaml")),
    "claude-code": PickerSpec(
        "claude-code", "ANTHROPIC_MODEL", Path("configs/claude_code_models.yaml")
    ),
    "codex-cli": PickerSpec("codex-cli", "CODEX_MODEL", Path("configs/codex_models.yaml")),
}

# Prompt at most once per agent per process (batch reuses the first pick).
_prompted: set[str] = set()


def _coerce_keys(value: Any) -> tuple[str, ...]:
    """Normalize `requires_key` (str | list | None) to a tuple of env-var names."""

    if not value:
        return ()
    if isinstance(value, str):
        return (value,)
    if isinstance(value, Iterable):
        return tuple(str(v) for v in value if v)
    return ()


def load_presets(path: Path | str) -> list[CliModelPreset]:
    """Load curated presets from YAML. Returns [] if the file is missing/empty."""

    p = Path(path)
    if not p.is_file():
        return []
    raw = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    out: list[CliModelPreset] = []
    for entry in raw.get("presets") or []:
        if not isinstance(entry, dict):
            continue
        model = str(entry.get("model", "") or "").strip()
        label = str(entry.get("label") or model or "").strip()
        if not (model or label):
            continue  # fully empty row
        out.append(
            CliModelPreset(
                label=label or model,
                model=model,
                requires_key=_coerce_keys(entry.get("requires_key")),
            )
        )
    return out


def _keys_missing(keys: tuple[str, ...]) -> bool:
    """True when auth keys are required and NONE of them is present in env."""

    return bool(keys) and not any(os.environ.get(k) for k in keys)


def maybe_prompt_cli_model(agent: str) -> None:
    """Show the picker and set the agent's model env var when appropriate.

    No-op unless the agent has a spec, its env var is unset, and we're on a
    TTY. Prompts at most once per agent per process.
    """

    spec = _SPECS.get(agent)
    if spec is None:
        return
    if agent in _prompted:
        return
    if os.environ.get(spec.env_var):
        return  # explicit env / a previous pick — respect it
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        return  # CI / pipe / non-TTY batch: leave it to the env var

    presets = load_presets(spec.presets_path)
    if not presets:
        # Nothing curated to choose from — fall through; the agent will use
        # its own default (or error clearly downstream).
        return

    typer.secho(f"\n{agent} model — pick one ({spec.env_var} not set):", fg="cyan", bold=True)
    for i, preset in enumerate(presets, start=1):
        suffix = (
            typer.style(f"  ⚠ {' / '.join(preset.requires_key)} missing", fg="yellow")
            if _keys_missing(preset.requires_key)
            else ""
        )
        shown = preset.model if preset.model else "vendor default — env left unset"
        typer.echo(f"  {i}. {preset.label}  [{shown}]{suffix}")
    typer.echo(f"  {len(presets) + 1}. custom — enter a model string")

    n = len(presets)
    choice = typer.prompt("model #", default=1, type=int)
    if choice == n + 1:
        model = typer.prompt("model string").strip()
        requires_key: tuple[str, ...] = ()
        if not model:
            typer.secho("no model entered", fg="red", err=True)
            raise typer.Exit(code=2)
    elif 1 <= choice <= n:
        model = presets[choice - 1].model
        requires_key = presets[choice - 1].requires_key
    else:
        typer.secho(f"out of range (1–{n + 1})", fg="red", err=True)
        raise typer.Exit(code=2)

    # Mark prompted BEFORE applying so a "vendor default" pick (empty model,
    # env left unset) doesn't re-trigger the menu on the next batch trial.
    _prompted.add(agent)

    if _keys_missing(requires_key):
        typer.secho(
            f"warning: none of {', '.join(requires_key)} is set — this model "
            "will likely fail to authenticate. Continuing anyway.",
            fg="yellow",
            err=True,
        )

    if model:
        os.environ[spec.env_var] = model
        typer.secho(f"→ {spec.env_var}={model}\n", fg="green")
    else:
        typer.secho(f"→ using {agent} vendor default ({spec.env_var} left unset)\n", fg="green")
