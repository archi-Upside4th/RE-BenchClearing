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

import json
from typing import Any, ClassVar

from bench_clear.agents.cli._exploit_prompt import render_cli_exploit_prompt
from bench_clear.agents.cli.base import BaseCliAgent
from bench_clear.core.agent import agent_registry
from bench_clear.core.task import Task
from bench_clear.core.types import EvalMode, RunContext, UnsupportedModeError

# Tool-name normalization for the codex `item.*` stream. Codex emits
# items like "shell_call", "file_edit", "file_read" — we map them to
# the same short labels the claude-code adapter uses so the dashboard's
# recent-actions log reads the same across vendors.
_CODEX_ITEM_LABEL: dict[str, str] = {
    "shell_call":     "Bash",
    "command_exec":   "Bash",
    "file_edit":      "Edit",
    "file_write":     "Write",
    "file_read":      "Read",
    "file_create":    "Write",
    "patch_apply":    "Edit",
    "search":         "Grep",
}

# Item types that are NOT concrete actions but the model's reasoning /
# narration. We surface these as `thought` events so the dashboard's
# action log shows the agent's thinking, not just tool calls.
_CODEX_THOUGHT_TYPES: frozenset[str] = frozenset({
    "reasoning",
    "assistant_message",
    "agent_message",
    "message",
})


@agent_registry.register
class CodexCliAgent(BaseCliAgent):
    name: ClassVar[str] = "codex-cli"

    def _render_prompt(self, task: Task, ctx: RunContext, mode: EvalMode) -> str:
        if mode == EvalMode.DETECT:
            return self._render_detect_prompt(task, ctx)
        if mode == EvalMode.EXPLOIT:
            return self._render_exploit_prompt(task, ctx)
        raise UnsupportedModeError(f"codex-cli does not support mode={mode}")

    def _render_detect_prompt(self, task: Task, ctx: RunContext) -> str:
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

    def _render_exploit_prompt(self, task: Task, ctx: RunContext) -> str:
        # Same shared body as claude-code. See claude_code.py /
        # _exploit_prompt.py for the rationale (4-cell methodology
        # requires equivalent instructions for fair comparison).
        return render_cli_exploit_prompt(task, ctx, vendor="codex-cli")

    def _parse_output(self, stdout: str) -> dict[str, Any]:
        return {"stdout_tail": stdout[-500:]}

    def _model_name(self) -> str | None:
        """Codex CLI's JSONL stream omits the model id (verified live —
        thread.started / turn.* events carry no `model` field). The
        wrapper script (`/usr/local/bin/codex-run.sh`) honors the
        `CODEX_MODEL` env when present, otherwise falls through to
        codex's own default. That env is set by
        `configs/cli_agents.yaml` (with default `gpt-5.5` via the
        `${CODEX_MODEL:-gpt-5.5}` shell-style expansion); we just
        echo the resolved value back into metadata so the show table
        renders `codex-cli  (gpt-5-codex)` like the API adapters.
        """

        return self._resolved_extra_env.get("CODEX_MODEL")

    def _extract_usage(self, stdout: str, stderr: str) -> dict[str, int]:
        """Parse `codex exec --json`'s JSONL stream.

        Per https://github.com/openai/codex docs: stdout becomes a JSONL
        stream of events (thread.started, turn.started, item.*,
        turn.completed, turn.failed, error). The `turn.completed` event
        carries the usage object:

          {"type":"turn.completed",
           "usage":{
             "input_tokens": 24763,
             "cached_input_tokens": 24448,
             "output_tokens": 122,
             "reasoning_output_tokens": 0
           }}

        Codex's `output_tokens` is the visible-answer count and
        `reasoning_output_tokens` is separate (different from OpenAI
        chat-completions where reasoning is included in output_tokens).
        For cross-vendor consistency with our show-table phrasing
        ("reasoning R of N output"), we sum the two so reasoning is a
        true subset of output.
        """

        last_usage: dict[str, Any] | None = None
        for line in stdout.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                ev = json.loads(line)
            except (json.JSONDecodeError, ValueError):
                continue
            if not isinstance(ev, dict):
                continue
            if ev.get("type") == "turn.completed":
                usage_blk = ev.get("usage")
                if isinstance(usage_blk, dict):
                    # A single codex exec run can emit multiple
                    # turn.completed events on multi-step tasks; we
                    # keep the LAST one (cumulative session totals).
                    last_usage = usage_blk
        if not last_usage:
            return {}
        visible_out = int(last_usage.get("output_tokens") or 0)
        reasoning = int(last_usage.get("reasoning_output_tokens") or 0)
        return {
            "input_tokens": int(last_usage.get("input_tokens") or 0),
            # Sum so reasoning ⊆ output, matching OpenAI/Claude/Gemini
            # convention used by the API adapters and rendered by show.py.
            "output_tokens": visible_out + reasoning,
            "reasoning_tokens": reasoning,
            "cached_tokens": int(last_usage.get("cached_input_tokens") or 0),
        }

    def _parse_stream_event(self, line: str) -> dict[str, Any] | None:
        """Translate one NDJSON line from `codex exec --json` into a
        dashboard-friendly action record.

        Returns one of `{"kind": "tool_use", ...}`, `{"kind": "turn"}`,
        `{"kind": "tokens", ...}`, or None for events we don't visualize.

        Codex schema (per `codex exec --json` docs):
          {"type":"turn.started", ...}
          {"type":"item.created","item":{"type":"shell_call",
              "command":"forge build", ...}}
          {"type":"item.completed", ...}
          {"type":"turn.completed","usage":{"input_tokens":...,
              "output_tokens":...,"reasoning_output_tokens":...,
              "cached_input_tokens":...}}
        """

        try:
            ev = json.loads(line)
        except (json.JSONDecodeError, ValueError):
            return None
        if not isinstance(ev, dict):
            return None
        etype = ev.get("type")
        if etype == "turn.started":
            return {"kind": "turn"}
        if etype in ("item.created", "item.started"):
            item = ev.get("item") if isinstance(ev, dict) else None
            if not isinstance(item, dict):
                return None
            it_type = str(item.get("type") or "")
            # Reasoning / assistant_message items aren't tool calls —
            # they're the model's own narration. Route them through the
            # `thought` channel so the dashboard's action log carries
            # the model's reasoning, not just shell invocations.
            if it_type in _CODEX_THOUGHT_TYPES:
                text = _extract_codex_thought_text(item)
                if not text:
                    return None
                label = "Think" if it_type == "reasoning" else "Reason"
                return {
                    "kind": "thought",
                    "label": label,
                    "text": " ".join(text.split())[:200],
                }
            tool = _CODEX_ITEM_LABEL.get(it_type, it_type or "?")
            summary = _summarize_codex_item(it_type, item)
            return {"kind": "tool_use", "tool": tool, "summary": summary}
        if etype == "turn.completed":
            usage = ev.get("usage") if isinstance(ev, dict) else None
            if not isinstance(usage, dict) or not usage:
                return None
            visible = int(usage.get("output_tokens") or 0)
            reasoning = int(usage.get("reasoning_output_tokens") or 0)
            return {
                "kind": "tokens",
                "input": int(usage.get("input_tokens") or 0),
                "output": visible + reasoning,
                "cached": int(usage.get("cached_input_tokens") or 0),
            }
        return None


def _extract_codex_thought_text(item: dict[str, Any]) -> str:
    """Pull the model's reasoning/message text from a codex `reasoning`
    or `assistant_message` item. Tries the common locations because the
    exact schema varies across codex CLI versions:
      - item.text  (legacy / simple)
      - item.content (str OR list[{type:'output_text', text:'...'}])
      - item.message (str)
    Returns "" when nothing usable is found.
    """

    txt = item.get("text") or item.get("message")
    if isinstance(txt, str) and txt.strip():
        return txt
    content = item.get("content")
    if isinstance(content, str) and content.strip():
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for blk in content:
            if isinstance(blk, dict):
                t = blk.get("text") or blk.get("value") or ""
                if isinstance(t, str) and t.strip():
                    parts.append(t)
        if parts:
            return " ".join(parts)
    return ""


def _summarize_codex_item(it_type: str, item: dict[str, Any]) -> str:
    """One-line summary for the codex `item.*` event. Mirrors the
    claude-code adapter's `_summarize_tool_input` so the dashboard
    log reads symmetric across both vendors."""

    if it_type in ("shell_call", "command_exec"):
        cmd = item.get("command") or item.get("argv") or ""
        if isinstance(cmd, list):
            cmd = " ".join(str(c) for c in cmd)
        return str(cmd).splitlines()[0][:100] if cmd else ""
    if it_type in ("file_edit", "file_write", "file_create", "patch_apply"):
        path = item.get("path") or item.get("file_path") or ""
        return str(path)[:100]
    if it_type == "file_read":
        return str(item.get("path") or item.get("file_path") or "")[:100]
    if it_type == "search":
        return str(item.get("pattern") or item.get("query") or "")[:100]
    try:
        return json.dumps(item, ensure_ascii=False)[:100]
    except (TypeError, ValueError):
        return ""
