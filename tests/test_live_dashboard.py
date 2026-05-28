"""Unit tests for the live TUI dashboard."""

from __future__ import annotations

import asyncio
import io
import json

import pytest
from rich.console import Console

from bench_clear.analysis.live_dashboard import (
    EVENT_TO_PHASE,
    LiveDashboard,
    estimate_cost_usd,
)


# A non-TTY StringIO console suppresses the alternate-screen switch and
# the Live thread, so the tests run instantly without leaking pixels into
# the terminal.
def _silent_console() -> Console:
    return Console(file=io.StringIO(), force_terminal=False, width=120)


# --------------------------------------------------------------------------- #
# Construction + lifecycle                                                     #
# --------------------------------------------------------------------------- #


def test_dashboard_basic_lifecycle_no_errors() -> None:
    """Exercise the public update API end-to-end without errors."""

    d = LiveDashboard(
        run_id="r1", task_id="task-foo", agent="claude-code",
        mode="exploit", timeout_s=600, console=_silent_console(),
    )
    with d:
        d.set_phase("setup", "starting")
        d.set_turn(1, max_turns=30)
        d.update_tokens(input=100, output=20, cached=10, model="claude-sonnet-4.5")
        d.log_action(tool="Bash", summary="forge build")
        d.update_judge("gpt-5.5", "pending")
        d.update_judge("gpt-5.5", "running")
        d.update_judge("gpt-5.5", "done")
        d.set_status("agent iterating on PoC")


def test_dashboard_exits_cleanly_on_exception() -> None:
    """__exit__ tears down the Live even when the with-block raised."""

    d = LiveDashboard(
        run_id="r2", task_id="t", agent="a", mode="detect",
        timeout_s=60, console=_silent_console(),
    )
    with pytest.raises(RuntimeError):
        with d:
            d.set_phase("agent", "running")
            raise RuntimeError("boom")
    # If teardown crashed we'd never reach here.


# --------------------------------------------------------------------------- #
# Cost estimation                                                              #
# --------------------------------------------------------------------------- #


def test_estimate_cost_zero_tokens() -> None:
    assert estimate_cost_usd(
        input_tokens=0, output_tokens=0, cached_tokens=0, model=None
    ) == 0.0


def test_estimate_cost_claude_sonnet_45() -> None:
    """1M input + 1M output on sonnet-4.5 = $3 + $15 = $18."""

    cost = estimate_cost_usd(
        input_tokens=1_000_000, output_tokens=1_000_000,
        cached_tokens=0, model="claude-sonnet-4.5",
    )
    assert cost == pytest.approx(18.0, rel=0.001)


def test_estimate_cost_cached_discount() -> None:
    """Cached input billed at 10% of normal rate."""

    # 1M input, of which 1M is cached → $3 * 0.1 = $0.30
    cost = estimate_cost_usd(
        input_tokens=1_000_000, output_tokens=0,
        cached_tokens=1_000_000, model="claude-sonnet-4.5",
    )
    assert cost == pytest.approx(0.30, rel=0.001)


def test_estimate_cost_fallback_unknown_model() -> None:
    """Unknown model uses the fallback rate ($5 in / $20 out per 1M)."""

    cost = estimate_cost_usd(
        input_tokens=1_000_000, output_tokens=0,
        cached_tokens=0, model="nonexistent-model-xyz",
    )
    assert cost == pytest.approx(5.0, rel=0.001)


def test_estimate_cost_longer_key_wins_substring() -> None:
    """`claude-opus-4.7` must not match the generic `claude` rate."""

    cost = estimate_cost_usd(
        input_tokens=1_000_000, output_tokens=0,
        cached_tokens=0, model="anthropic/claude-opus-4.7",
    )
    # opus-4.7 input is $15/M
    assert cost == pytest.approx(15.0, rel=0.001)


# --------------------------------------------------------------------------- #
# Action log bounded length                                                    #
# --------------------------------------------------------------------------- #


def test_action_log_keeps_only_last_50() -> None:
    """Logging 60 actions retains exactly the 50 most recent.

    Cap bumped from 5 → 50 so the dashboard's recent-actions panel
    fills the available vertical space instead of leaving ~80% of
    the box empty.
    """

    d = LiveDashboard(
        run_id="r3", task_id="t", agent="a", mode="detect",
        timeout_s=60, console=_silent_console(),
    )
    with d:
        for i in range(60):
            d.log_action(tool="Bash", summary=f"step {i}")
        actions = list(d._state.actions)  # private state inspection
    assert len(actions) == 50
    # The first 10 should have been evicted; we keep step 10..59.
    summaries = [a.summary for a in actions]
    assert summaries == [f"step {i}" for i in range(10, 60)]


def test_token_updates_accumulate() -> None:
    """update_tokens() sums incrementally."""

    d = LiveDashboard(
        run_id="r4", task_id="t", agent="a", mode="detect",
        timeout_s=60, console=_silent_console(),
    )
    with d:
        d.update_tokens(input=100, output=50)
        d.update_tokens(input=200, output=10, cached=30)
        toks = d._state.tokens
    assert toks.input == 300
    assert toks.output == 60
    assert toks.cached == 30


# --------------------------------------------------------------------------- #
# Event mapping                                                                #
# --------------------------------------------------------------------------- #


def test_event_mapping_covers_known_events() -> None:
    """All the events the harness emits have a phase mapping."""

    expected = {
        "run_start", "exploit_env_up", "exploit_funded",
        "exploit_deployed", "agent_output", "grade", "run_end",
    }
    assert expected.issubset(EVENT_TO_PHASE.keys())


def test_dashboard_on_event_updates_phase() -> None:
    """on_event(name, payload) advances the phase state."""

    d = LiveDashboard(
        run_id="r5", task_id="t", agent="a", mode="exploit",
        timeout_s=60, console=_silent_console(),
    )
    with d:
        d.on_event("exploit_funded", {"wei": 100 * 10**18})
        assert d._state.phase.name == "funding"
        d.on_event("exploit_deployed", {"addresses": {"VAULT_ADDRESS": "0x1"}})
        assert d._state.phase.name == "deployed"
        d.on_event(
            "grade", {"label": "drained", "score": 1.0, "grader": "poc-runner"}
        )
        assert d._state.phase.name == "done"


def test_dashboard_on_event_extracts_tokens_from_agent_output() -> None:
    """Token counts in metadata.input/output_tokens populate the tokens panel."""

    d = LiveDashboard(
        run_id="r6", task_id="t", agent="a", mode="detect",
        timeout_s=60, console=_silent_console(),
    )
    with d:
        d.on_event("agent_output", {
            "metadata": {
                "input_tokens": 1234,
                "output_tokens": 56,
                "cached_tokens": 789,
                "model": "claude-sonnet-4.5",
            }
        })
        assert d._state.tokens.input == 1234
        assert d._state.tokens.output == 56
        assert d._state.tokens.cached == 789
        assert d._state.tokens.model == "claude-sonnet-4.5"


# --------------------------------------------------------------------------- #
# Stream-event parsers                                                         #
# --------------------------------------------------------------------------- #


def test_claude_code_parse_stream_event_tool_use() -> None:
    """Stream-json `type=assistant` with tool_use yields a tool action."""

    from bench_clear.agents.cli.claude_code import ClaudeCodeAgent

    a = ClaudeCodeAgent.__new__(ClaudeCodeAgent)
    line = json.dumps({
        "type": "assistant",
        "message": {"content": [
            {"type": "tool_use", "name": "Bash",
             "input": {"command": "forge build --root /workspace/code"}}
        ]},
    })
    ev = a._parse_stream_event(line)
    assert ev is not None
    assert ev["kind"] == "tool_use"
    assert ev["tool"] == "Bash"
    assert "forge build" in ev["summary"]


def test_claude_code_parse_stream_event_result_tokens() -> None:
    """Terminal `type=result` event surfaces token totals."""

    from bench_clear.agents.cli.claude_code import ClaudeCodeAgent

    a = ClaudeCodeAgent.__new__(ClaudeCodeAgent)
    line = json.dumps({
        "type": "result", "subtype": "success",
        "usage": {
            "input_tokens": 1000, "output_tokens": 200,
            "cache_read_input_tokens": 500,
        },
        "total_cost_usd": 0.0123,
    })
    ev = a._parse_stream_event(line)
    assert ev is not None
    assert ev["kind"] == "tokens"
    assert ev["input"] == 1000
    assert ev["output"] == 200
    assert ev["cached"] == 500


def test_claude_code_extract_usage_from_stream_json() -> None:
    """The NDJSON stdout's terminal `result` event still feeds token counts."""

    from bench_clear.agents.cli.claude_code import ClaudeCodeAgent

    a = ClaudeCodeAgent.__new__(ClaudeCodeAgent)
    stdout = "\n".join([
        json.dumps({"type": "system", "subtype": "init"}),
        json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": "..."}]}}),
        json.dumps({
            "type": "result", "subtype": "success",
            "usage": {
                "input_tokens": 12345, "output_tokens": 678,
                "cache_read_input_tokens": 10000,
                "cache_creation_input_tokens": 2345,
            },
        }),
    ])
    out = a._extract_usage(stdout, stderr="")
    assert out["input_tokens"] == 12345
    assert out["output_tokens"] == 678
    assert out["cached_tokens"] == 10000


def test_codex_cli_parse_stream_event() -> None:
    """`item.created` events become tool actions; `turn.completed` yields tokens."""

    from bench_clear.agents.cli.codex_cli import CodexCliAgent

    a = CodexCliAgent.__new__(CodexCliAgent)
    item_line = json.dumps({
        "type": "item.created",
        "item": {"type": "shell_call", "command": "forge build"},
    })
    ev = a._parse_stream_event(item_line)
    assert ev is not None
    assert ev["kind"] == "tool_use"
    assert ev["tool"] == "Bash"
    assert "forge build" in ev["summary"]

    tokens_line = json.dumps({
        "type": "turn.completed",
        "usage": {
            "input_tokens": 5000, "output_tokens": 100,
            "reasoning_output_tokens": 50,
            "cached_input_tokens": 1000,
        },
    })
    ev2 = a._parse_stream_event(tokens_line)
    assert ev2 is not None
    assert ev2["kind"] == "tokens"
    # Codex: output = visible + reasoning so reasoning ⊆ output.
    assert ev2["output"] == 150
    assert ev2["cached"] == 1000


def test_parse_stream_event_returns_none_on_garbage() -> None:
    from bench_clear.agents.cli.claude_code import ClaudeCodeAgent

    a = ClaudeCodeAgent.__new__(ClaudeCodeAgent)
    assert a._parse_stream_event("not json") is None
    assert a._parse_stream_event("") is None
    assert a._parse_stream_event(json.dumps({"type": "unknown"})) is None


# --------------------------------------------------------------------------- #
# Legacy code path: ctx.dashboard = None must still work                       #
# --------------------------------------------------------------------------- #


def test_base_cli_agent_runs_without_dashboard(tmp_path, monkeypatch) -> None:
    """When ctx.dashboard is None, BaseCliAgent.run takes the legacy
    blocking-container.run path. We stub the container so no real
    docker call happens — the assertion is that the run() body still
    returns a populated AgentOutput without ever touching streaming."""

    from bench_clear.agents.cli.base import BaseCliAgent, CliAgentConfig
    from bench_clear.core.task import Task
    from bench_clear.core.types import (
        AgentOutput,
        ContainerResult,
        EvalMode,
        ExecResult,
        RunContext,
    )

    # Concrete BaseCliAgent subclass for the test.
    class _Adapter(BaseCliAgent):
        name = "test-adapter"
        supported_modes = {EvalMode.DETECT}
        def _render_prompt(self, task, ctx, mode):  # noqa: ANN001
            return "hello"
        def _parse_output(self, stdout):  # noqa: ANN001
            return {"x": 1}

    # Fake container with the minimum exec/run shape.
    class _FakeContainer:
        def __init__(self):
            self.cmds = []
        async def exec(self, cmd):  # noqa: ANN001
            self.cmds.append(("exec", cmd))
            return ExecResult(exit_code=0, output="")
        async def run(self, cmd, timeout):  # noqa: ANN001
            self.cmds.append(("run", cmd))
            return ContainerResult(exit_code=0, stdout="", stderr="", timed_out=False)
        # If the dashboard path is wrongly taken, this would be called
        # and the assertion below catches it.
        async def run_streaming(self, cmd, timeout, on_stdout_line=None):  # noqa: ANN001
            raise AssertionError("run_streaming should not be invoked when ctx.dashboard is None")

    cfg = CliAgentConfig(image="x", invocation=["echo"], timeout_s=10)
    adapter = _Adapter.__new__(_Adapter)
    adapter.cfg = cfg
    adapter.container = _FakeContainer()

    # Minimal task — Task.from_dir would be heavier; we hand-craft.
    # incident_id is a property that reads manifest.incident_id, so we
    # stub a tiny object with that single attribute.
    class _StubManifest:
        incident_id = "t"
    task = Task(manifest=_StubManifest(), task_dir=tmp_path)  # type: ignore[arg-type]

    # A RunContext with dashboard=None.
    class _Storage:
        def write_event(self, *a, **k): pass  # noqa: ANN001
    ctx = RunContext(run_id="r", network_mode="allowed", storage=_Storage())

    out: AgentOutput = asyncio.run(adapter.run(task, EvalMode.DETECT, ctx))
    assert isinstance(out, AgentOutput)
    # `run` (blocking) must have been called, NOT run_streaming.
    assert any(c[0] == "run" for c in adapter.container.cmds)


# --------------------------------------------------------------------------- #
# JsonlWriter callback fan-out                                                 #
# --------------------------------------------------------------------------- #


def test_jsonl_writer_fans_out_to_subscribers(tmp_path) -> None:
    """Every write_event invokes registered subscribers post-flush."""

    from bench_clear.core.storage import JsonlWriter

    w = JsonlWriter("rid-subscribe", base_dir=tmp_path)
    received: list[tuple[str, dict]] = []
    w.subscribe(lambda et, payload: received.append((et, payload)))
    w.write_event("run_start", {"x": 1})
    w.write_event("run_end", {"ok": True})
    assert received == [("run_start", {"x": 1}), ("run_end", {"ok": True})]


def test_jsonl_writer_subscriber_exception_does_not_break_writes(tmp_path) -> None:
    """A throwing subscriber must not crash the write loop."""

    from bench_clear.core.storage import JsonlWriter

    w = JsonlWriter("rid-throw", base_dir=tmp_path)
    w.subscribe(lambda et, payload: (_ for _ in ()).throw(RuntimeError("nope")))
    # If the subscriber's exception leaked out, this would raise.
    w.write_event("run_start", {})
    # File must have the line on disk.
    line = (tmp_path / "rid-throw.jsonl").read_text().strip()
    assert '"event_type": "run_start"' in line
