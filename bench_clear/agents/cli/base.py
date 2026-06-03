"""CLI-based agent base — runs an external CLI inside a Container and parses stdout."""

from __future__ import annotations

import logging
import os
import re
from abc import abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar

import yaml

# Shell-style `${VAR:-default}` placeholder (with default fallback) and
# braced `${VAR}` placeholder. `os.path.expandvars` handles `$VAR` /
# `${VAR}` but NOT the `:-default` form, which we use in
# `configs/cli_agents.yaml` (e.g. `CODEX_MODEL: "${CODEX_MODEL:-gpt-5.5}"`).
# Without expansion, the literal string `${CODEX_MODEL:-gpt-5.5}` ended
# up in the container env, and codex-cli treated it as an unknown
# model id (failed silently or fell through to a wrong default).
_ENV_DEFAULT_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*):-([^}]*)\}")
_ENV_BRACED_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


def _expand_env(value: Any) -> Any:
    """Expand `${VAR:-default}` / `${VAR}` / `$VAR` in a string.

    Resolution order:
      1. `${VAR:-default}` → `os.environ[VAR]` if non-empty, else `default`
      2. `${VAR}`          → `os.environ[VAR]` (or empty if unset)
      3. plain `$VAR`      → delegated to os.path.expandvars

    Non-string values pass through unchanged.
    """

    if not isinstance(value, str):
        return value

    def repl_default(match: re.Match[str]) -> str:
        name, default = match.group(1), match.group(2)
        return os.environ.get(name) or default

    expanded = _ENV_DEFAULT_RE.sub(repl_default, value)
    expanded = _ENV_BRACED_RE.sub(lambda m: os.environ.get(m.group(1), ""), expanded)
    return os.path.expandvars(expanded)

from bench_clear.core.agent import AgentAdapter
from bench_clear.core.container import Container
from bench_clear.core.task import Task
from bench_clear.core.types import AgentOutput, EvalMode, RunContext

logger = logging.getLogger("bench_clear.cli_agent")

_CLI_CONFIG_PATH = Path("configs/cli_agents.yaml")


def _render_thinking_md(
    *, rid: str, task_id: str, agent: str, mode: str, events: list[dict[str, Any]],
) -> str:
    """Render an agent's full reasoning + tool transcript as Markdown.

    One entry per stream event in chronological order. Tool calls
    rendered as bold ALL-CAPS labels with their summary inline;
    Think / Reason blocks rendered as block quotes so they read
    naturally. Lets the user re-read the agent's chain of thought
    after the run without having to dig through jsonl.
    """

    lines = [
        f"# Thinking process — `{rid}`",
        f"task: `{task_id}` · agent: `{agent}` · mode: `{mode}` · events: {len(events)}",
        "",
    ]
    for ev in events:
        elapsed = ev.get("elapsed_s", 0)
        kind = ev.get("kind")
        ts = f"`{elapsed:6.2f}s`"
        if kind == "tool_use":
            tool = ev.get("tool", "?")
            summary = ev.get("summary", "")
            lines.append(f"- {ts}  **{tool}**  `{summary}`")
        elif kind == "thought":
            label = ev.get("label", "Think")
            text = ev.get("text", "")
            lines.append(f"- {ts}  *{label}*")
            for sub in text.splitlines() or [text]:
                lines.append(f"  > {sub}")
        else:
            lines.append(f"- {ts}  {kind}  {ev}")
    return "\n".join(lines) + "\n"


@dataclass(slots=True)
class CliAgentConfig:
    image: str
    invocation: list[str]  # template; "{prompt_file}" placeholders allowed
    timeout_s: int = 600
    extra_env: dict[str, str] | None = None
    tool_restrictions: dict[str, Any] | None = None  # interpreted by sub-adapter


def load_cli_config(name: str, path: Path | str = _CLI_CONFIG_PATH) -> CliAgentConfig:
    """Load `configs/cli_agents.yaml` entry for the given agent name.

    Performs shell-style env-var substitution on string values in
    `extra_env`:
      - ``"${ANTHROPIC_API_KEY}"`` → real key from os.environ
      - ``"${ANTHROPIC_API_KEY:-}"`` → key if set, else empty string
        (useful when an alternative auth path like
        ``CLAUDE_CODE_OAUTH_TOKEN`` is also wired into the same
        container — Claude Code picks whichever non-empty value
        it finds, OAuth wins when both are set)
      - ``"${CODEX_MODEL:-gpt-5.5}"`` → CODEX_MODEL if set, else gpt-5.5
    """

    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    entry = raw.get(name)
    if not entry:
        raise KeyError(f"no cli_agents.yaml entry for {name!r}")
    env_raw = entry.get("extra_env") or {}
    env_expanded = {k: _expand_env(v) for k, v in env_raw.items()}
    return CliAgentConfig(
        image=str(entry["image"]),
        invocation=list(entry["invocation"]),
        timeout_s=int(entry.get("timeout_s", 600)),
        extra_env=env_expanded or None,
        tool_restrictions=entry.get("tool_restrictions"),
    )


class BaseCliAgent(AgentAdapter):
    """Run a CLI tool inside the per-run container and capture its output.

    Flow:
      1. Harness mounts /workspace (rw) and /workspace/code (ro) into
         the per-run container. In exploit mode, /workspace/poc is
         additionally mounted rw so anything the agent writes under
         that directory lands on the host at <task_dir>/poc/.
      2. We write the rendered prompt to /workspace/prompt.txt.
      3. Invoke the CLI per cli_agents.yaml. The CLI is expected to
         read its task from the prompt and write a mode-appropriate
         output file:
           - DETECT  → /workspace/audit.md (markdown audit report)
           - EXPLOIT → /workspace/poc/Exploit.s.sol (forge PoC script)
         The rendered prompt MUST instruct the agent to write to the
         correct path for the mode the run was invoked with.
      4. After exit, read the mode-appropriate output file as the
         canonical `raw`. If the file is absent or empty (CLI crashed
         / ignored the instruction), fall back to stdout so we
         surface SOMETHING to the judge rather than silent empty.
    """

    supported_modes: ClassVar[set[EvalMode]] = {EvalMode.DETECT, EvalMode.EXPLOIT}
    # Per-mode output paths. Subclasses inherit these defaults; override
    # ONLY if they truly need a different convention for some reason.
    # The keys MUST cover every mode in `supported_modes` — `run()` will
    # KeyError loudly otherwise (the bug we're fixing was caused by a
    # single hardcoded `output_file_path` that silently misdirected
    # exploit-mode runs to /workspace/audit.md).
    output_file_paths: ClassVar[dict[EvalMode, str]] = {
        EvalMode.DETECT: "/workspace/audit.md",
        EvalMode.EXPLOIT: "/workspace/poc/Exploit.s.sol",
    }

    def _output_file_path(self, mode: EvalMode) -> str:
        """Where the CLI is expected to write its mode-appropriate output."""

        return self.output_file_paths[mode]

    def __init__(self, *, cfg: CliAgentConfig | None = None, container: Container | None = None) -> None:
        # When invoked from `bench-clear run`, no cfg is passed — load from yaml by name.
        self.cfg = cfg or load_cli_config(self.name)
        self.container = container

    @abstractmethod
    def _render_prompt(self, task: Task, ctx: RunContext, mode: EvalMode) -> str: ...

    @abstractmethod
    def _parse_output(self, stdout: str) -> dict[str, Any]: ...

    def _model_name(self) -> str | None:
        """Override to expose the model identifier the CLI is using.

        CLI agents wrap external tools that don't reliably emit their
        underlying model name in stdout/stderr. When the model is known
        from elsewhere (env, config), subclasses return it here so
        show.py can render `agent  (model)` next to the agent name —
        matching the API-adapter convention.

        Default: None → show.py just prints the agent name without a
        model parenthetical.
        """

        return None

    def _extract_served_model(self, stdout: str, stderr: str) -> str | None:
        """Override to surface the vendor-declared `served_model` id from
        the CLI's machine-readable output.

        Distinct from `_model_name()`, which returns what the harness
        REQUESTED (typically resolved from env / config). `served_model`
        is what the vendor actually used — they may silently route an
        alias like `opus` to a specific snapshot like
        `claude-opus-4-7-20251015`, OR (the C10 audit case) reroute to
        a completely different model. The mismatch lights up an audit
        warning in `bench show`.

        Default: None — the subclass either can't extract it or doesn't
        try. show.py renders `(opus)` instead of `(opus → snapshot)`.
        """

        return None

    def _extract_usage(self, stdout: str, stderr: str) -> dict[str, int]:
        """Override to surface token usage from the CLI's stdout/stderr.

        The CLI tools we wrap emit token-usage telemetry in their
        machine-readable output modes (Claude Code's `--output-format json`
        embeds a `usage` object; Codex CLI's `--json` JSONL stream's
        `turn.completed` event carries it). Each subclass implements its
        own parser and returns a dict with any subset of these keys —
        unknown keys are ignored, missing keys default to 0 downstream:

          - input_tokens     : prompt tokens consumed
          - output_tokens    : completion + reasoning tokens combined
                               (matches our API-adapter convention so
                               show.py's "reasoning R (of N output)"
                               cross-vendor phrasing reads correctly)
          - reasoning_tokens : subset of output_tokens spent on internal
                               thinking. 0 for non-reasoning models /
                               vendors that don't break this out.
          - cached_tokens    : prompt-cache hits (subset of input_tokens)

        Default implementation returns an empty dict — the show table
        then hides the rows, matching the pre-token-tracking behaviour.
        """

        return {}

    @property
    def _resolved_extra_env(self) -> dict[str, str]:
        """Convenience accessor: cfg.extra_env coerced to dict (never
        None). Subclasses' `_model_name()` use this when the model id
        is carried in an env var that the harness set via
        configs/cli_agents.yaml (post-`_expand_env`)."""

        return dict(self.cfg.extra_env or {})

    async def _read_output_file(self, mode: EvalMode) -> str:
        """Read the agent's mode-appropriate output file from the
        container. Returns "" if absent / unreadable so callers can fall
        back to stdout."""

        if self.container is None:
            return ""
        # `cat` returns non-zero on missing file; ExecResult.output is
        # still safe to read (it'll just be empty). We don't error on
        # absence — callers handle the empty case.
        res = await self.container.exec(["cat", self._output_file_path(mode)])
        if res.exit_code != 0:
            return ""
        return res.output

    async def run(self, task: Task, mode: EvalMode, ctx: RunContext) -> AgentOutput:
        self.assert_supports(mode)
        prompt = self._render_prompt(task, ctx, mode)

        # Cell-4: when the harness was invoked with --skill <path>, the
        # skill markdown is mounted read-only at /workspace/skills/SKILL.md
        # by cli.py. Prepend a brief instruction telling the CLI agent to
        # read it first, so the audit methodology is actually consulted.
        # Centralized here so all CLI adapters (claude-code, codex-cli,
        # hermes) benefit without per-subclass _render_prompt edits.
        if ctx.skill_path is not None:
            prompt = (
                "Read /workspace/skills/SKILL.md FIRST. It contains the audit "
                "methodology you MUST follow for this task. Then proceed.\n\n"
                + prompt
            )

        if self.container is None:
            return AgentOutput(raw=prompt, parsed={}, metadata={"dry_run": True})

        prompt_path = "/workspace/prompt.txt"
        await self.container.exec(["bash", "-lc", f"cat > {prompt_path} <<'EOF'\n{prompt}\nEOF"])

        cmd = [c.replace("{prompt_file}", prompt_path) for c in self.cfg.invocation]

        # Anchor for thinking_log timestamps + persistent transcript file.
        import time as _time
        _start_t = _time.monotonic()

        # Live-dashboard path: parse each NDJSON line as it arrives so
        # the dashboard can show the agent's tool-use progress in
        # real time. When `ctx.dashboard is None` (CI / --no-live /
        # tests), we fall through to the legacy blocking `container.run`
        # path so behavior is byte-identical to before this feature
        # landed — same return shape, same usage parsing, same files.
        dashboard = getattr(ctx, "dashboard", None)
        parse_stream = getattr(self, "_parse_stream_event", None)
        # Capture EVERY thinking/tool event regardless of dashboard state
        # so we can dump the full transcript to runs/thinking_process/
        # at the end. The dashboard's bounded 50-entry queue is for
        # visibility; this list is for the persistent record.
        thinking_log: list[dict[str, Any]] = []
        if callable(parse_stream) and (dashboard is not None or True):
            turn_counter = {"n": 0}

            def _dispatch(ev: dict[str, Any]) -> None:
                kind = ev.get("kind")
                # Always record to thinking_log (used post-run to write
                # the persistent transcript). Dashboard calls are gated.
                if kind in ("tool_use", "thought"):
                    import time as _t
                    thinking_log.append({
                        "elapsed_s": round(_t.monotonic() - _start_t, 2),
                        **ev,
                    })
                if dashboard is None:
                    return
                if kind == "tool_use":
                    dashboard.log_action(
                        tool=str(ev.get("tool") or "?"),
                        summary=str(ev.get("summary") or ""),
                    )
                    turn_counter["n"] += 1
                    dashboard.set_turn(turn_counter["n"])
                elif kind == "thought":
                    dashboard.log_action(
                        tool=str(ev.get("label") or "Think"),
                        summary=str(ev.get("text") or ""),
                    )
                    turn_counter["n"] += 1
                    dashboard.set_turn(turn_counter["n"])
                elif kind == "turn":
                    turn_counter["n"] += 1
                    dashboard.set_turn(turn_counter["n"])
                elif kind == "tokens":
                    dashboard.update_tokens(
                        input=int(ev.get("input") or 0),
                        output=int(ev.get("output") or 0),
                        cached=int(ev.get("cached") or 0),
                    )

            def _on_line(line: str) -> None:
                try:
                    ev = parse_stream(line)
                except Exception:  # noqa: BLE001
                    return
                if not ev:
                    return
                # One stream-json line can carry MULTIPLE dashboard events
                # (e.g. claude's assistant message with both `text` and
                # `tool_use` blocks). `_parse_stream_event` returns the
                # first event as the top-level dict and the rest under
                # `_extra`. Drain them all in order.
                _dispatch(ev)
                for extra in ev.get("_extra") or []:
                    _dispatch(extra)
            # Surface a sensible default phase / status so the dashboard
            # doesn't sit on "setup" while the CLI binary churns. Guard on
            # None: the streaming branch is entered whenever parse_stream
            # is callable (to capture the full transcript), even when no
            # dashboard is wired (--no-live / non-TTY / CI). Without this
            # guard the CLI agent crashes with AttributeError the moment
            # live rendering is off.
            if dashboard is not None:
                dashboard.set_phase("agent", f"{self.name} running")
            result = await self.container.run_streaming(
                cmd, timeout=self.cfg.timeout_s, on_stdout_line=_on_line,
            )
        else:
            result = await self.container.run(cmd, timeout=self.cfg.timeout_s)

        # Snapshot wall-clock the MOMENT the CLI binary returns — BEFORE the
        # harness tail (reading the output file out of the container, parsing
        # usage, dumping the transcript). latency_s must reflect the agent's
        # work only, not these post-processing steps.
        _elapsed_s = round(_time.monotonic() - _start_t, 2)

        # Canonical raw = the mode-appropriate file the agent wrote
        # (detect: audit.md; exploit: poc/Exploit.s.sol). The CLI's
        # stdout is typically tool-use chatter ("Reading file X…") and
        # doesn't contain the actual deliverable — that goes to the
        # output file.
        output_path = self._output_file_path(mode)
        file_contents = await self._read_output_file(mode)
        raw = file_contents if file_contents.strip() else result.stdout

        usage = self._extract_usage(result.stdout, result.stderr)
        model = self._model_name()
        served_model = self._extract_served_model(result.stdout, result.stderr)

        # Persist the full agent reasoning + tool transcript so the user
        # can re-read the agent's chain of thought after the run. The
        # dashboard's recent-actions panel is bounded to 50 entries for
        # screen-space; this file has everything. Path mirrors
        # runs/reports/ convention so they're trivially diff-able.
        thinking_path: str | None = None
        if thinking_log:
            try:
                from bench_clear.core.paths import thinking_dir
                _td = thinking_dir()
                _td.mkdir(parents=True, exist_ok=True)
                _safe = lambda s: "".join(c if c.isalnum() or c in "-._" else "_" for c in str(s))
                _fname = (
                    f"{_safe(ctx.run_id)}__{_safe(task.incident_id)}__"
                    f"{_safe(self.name)}__{_safe(mode.value)}.md"
                )
                _path = _td / _fname
                _path.write_text(_render_thinking_md(
                    rid=ctx.run_id, task_id=task.incident_id,
                    agent=self.name, mode=mode.value, events=thinking_log,
                ), encoding="utf-8")
                thinking_path = str(_path)
            except Exception as _e:  # noqa: BLE001 — never fail the run on a transcript write
                logger.warning("thinking_process dump failed: %r", _e)

        return AgentOutput(
            raw=raw,
            parsed=self._parse_output(result.stdout),
            metadata={
                "exit_code": result.exit_code,
                "stderr_tail": result.stderr[-1000:],
                "timed_out": result.timed_out,
                # Surface BOTH so post-mortem can tell whether the CLI
                # respected the mode-appropriate output-file convention.
                "output_file_path": output_path,
                "output_file_bytes": len(file_contents),
                # Back-compat alias so existing show.py / tooling that
                # references `audit_file_bytes` keeps working in detect
                # mode; in exploit mode it equals the PoC byte count.
                "audit_file_bytes": len(file_contents),
                "stdout_bytes": len(result.stdout),
                "raw_source": output_path if file_contents.strip() else "stdout",
                # Path to the full agent reasoning transcript (None when
                # the agent didn't produce any think/reason events —
                # legacy single-JSON output mode, mostly).
                "thinking_process_path": thinking_path,
                # Wall-clock seconds the agent (CLI binary) spent
                # thinking + tool-using inside its container. For
                # exploit mode this is usually 90%+ of total runtime
                # — without it the `time` row in bench show showed
                # only the ~4s harness phases (anvil + deploy + score)
                # and looked like nothing took any time.
                "latency_s": _elapsed_s,
                # Underlying model id (e.g. "gpt-5-codex"). CLI tools
                # don't always emit this in their JSON output, so the
                # subclass derives it from env/config via _model_name().
                # None when the subclass can't determine it — show.py
                # then renders just the agent name without parenthetical.
                "model": model,
                # Vendor-declared id of the model that actually served
                # the request (parsed from the CLI's machine-readable
                # output if present). Compared against `model` by the
                # C10 audit check at render time. None on agents that
                # don't surface it (codex-cli's JSONL stream omits it).
                "served_model": served_model,
                # Token usage from the CLI's machine-readable output.
                # 0 when the CLI didn't emit usage in a form our
                # subclass could parse — show.py renders the rows
                # accordingly (explicit "0" vs hidden vs n/a).
                "input_tokens": int(usage.get("input_tokens", 0)),
                "output_tokens": int(usage.get("output_tokens", 0)),
                "reasoning_tokens": int(usage.get("reasoning_tokens", 0)),
                "cached_tokens": int(usage.get("cached_tokens", 0)),
                # Cache-creation tokens (Anthropic only; charged at
                # 1.25x input). 0 for vendors that don't expose this
                # field — show.py treats absent as 0.
                "cache_creation_tokens": int(usage.get("cache_creation_tokens", 0)),
            },
        )
