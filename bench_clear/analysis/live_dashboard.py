"""Live, full-screen TUI dashboard rendered during `bench run`.

This is a pure-visualization layer wrapped around the existing JSONL
event stream and CLI-agent stdout. It does not change grading, agent
behavior, or persisted events — `--no-live` (or `RunContext.dashboard
is None`) hits exactly the same code paths the CLI has always run.

Design notes
------------
* Uses `rich.live.Live` in `screen=True` mode so the dashboard takes
  over the alternate screen buffer. On exit (including via exception),
  the terminal state is restored automatically.
* All `update_*` methods take a `threading.Lock` before mutating shared
  state. The dashboard is touched from:
    - the main asyncio event loop (CLI / harness phase transitions),
    - the agent's stdout-stream reader thread (Bash/Edit/tool actions),
    - asyncio.gather over judge backends (judge spinners).
  Using a single mutex keeps render state consistent across all three.
* Token / cost panel updates are accumulated incrementally so callers
  can stream `(input=12, output=4)` deltas per turn without recomputing
  totals themselves.
* Cost is an estimate, surfaced as `~$X` to keep the UI honest.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from rich.console import Console, Group
from rich.layout import Layout
from rich.live import Live
from rich.panel import Panel
from rich.spinner import Spinner
from rich.table import Table
from rich.text import Text

if TYPE_CHECKING:
    from types import TracebackType

# --------------------------------------------------------------------------- #
# Cost-estimation lookup. $ per 1M tokens, by best-effort model id substring.   #
# --------------------------------------------------------------------------- #
#
# Caller-supplied model ids vary wildly (e.g. "claude-sonnet-4.5",
# "gpt-5.5", "gemini-2.5-flash", "openrouter/anthropic/sonnet"). We do
# case-insensitive substring matching, longest-key-first, so a generic
# "gpt" fallback doesn't shadow a specific "gpt-5.5".
#
# Cached input tokens get a 10x discount (matches Anthropic's published
# prompt-cache pricing; OpenAI uses ~50% for cached input, but 10x is
# close enough for an ESTIMATE shown as `~$X`).
_PRICING_PER_M_USD: dict[str, tuple[float, float]] = {
    # (input_per_M, output_per_M)
    "claude-opus-4.7":   (15.0, 75.0),
    "claude-opus-4.6":   (15.0, 75.0),
    "claude-opus-4":     (15.0, 75.0),
    "claude-sonnet-4.7": (3.0,  15.0),
    "claude-sonnet-4.6": (3.0,  15.0),
    "claude-sonnet-4.5": (3.0,  15.0),
    "claude-sonnet-4":   (3.0,  15.0),
    "claude-haiku":      (0.80, 4.00),
    "gpt-5.5":           (5.0,  20.0),
    "gpt-5":             (5.0,  20.0),
    "gpt-4o":            (2.5,  10.0),
    "o1":                (15.0, 60.0),
    "gemini-2.5-flash":  (0.30, 2.50),
    "gemini-2.5-pro":    (1.25, 5.0),
    "gemini-pro":        (1.25, 5.0),
}
_CACHED_DISCOUNT = 0.1
_FALLBACK_INPUT_USD_PER_M = 5.0
_FALLBACK_OUTPUT_USD_PER_M = 20.0


def estimate_cost_usd(
    *, input_tokens: int, output_tokens: int, cached_tokens: int, model: str | None
) -> float:
    """Estimate cost in USD for the given token counts + model.

    `cached_tokens` is treated as a subset of `input_tokens` priced at
    10% of the normal input rate (Anthropic-style prompt-cache discount).
    Unknown model → fallback rate. Returns 0.0 when all token counts are
    zero (no API call made yet).
    """

    if input_tokens <= 0 and output_tokens <= 0:
        return 0.0
    in_rate = _FALLBACK_INPUT_USD_PER_M
    out_rate = _FALLBACK_OUTPUT_USD_PER_M
    if model:
        model_l = model.lower()
        # Longest key first so "claude-sonnet-4.5" wins over a hypothetical
        # bare "claude" entry. Sort once per call — table is tiny.
        for key in sorted(_PRICING_PER_M_USD.keys(), key=len, reverse=True):
            if key in model_l:
                in_rate, out_rate = _PRICING_PER_M_USD[key]
                break
    cached = max(0, min(cached_tokens, input_tokens))
    uncached = max(0, input_tokens - cached)
    cost = (
        uncached * in_rate / 1_000_000.0
        + cached * in_rate * _CACHED_DISCOUNT / 1_000_000.0
        + output_tokens * out_rate / 1_000_000.0
    )
    return cost


# --------------------------------------------------------------------------- #
# Phase mapping from JSONL event names → human label.                          #
# --------------------------------------------------------------------------- #
#
# Source events come from `bench_clear/modes/exploit_harness.py` and the
# top-level `bench_clear/cli.py::run` (which writes run_start / run_end /
# agent_output / grade). Detect mode skips the anvil/funding/deploy
# events entirely — the dashboard simply never receives them.

EVENT_TO_PHASE: dict[str, tuple[str, str]] = {
    "run_start":              ("setup",     "preparing harness"),
    "network_blocked_up":     ("setup",     "egress proxy up"),
    "exploit_env_up":         ("anvil_boot", "anvil + veto up"),
    "exploit_funded":         ("funding",   "attacker EOA funded"),
    "exploit_deployed":       ("deployed",  "deploy script complete"),
    "exploit_poc_extracted":  ("agent",     "PoC extracted from markdown"),
    "agent_output":           ("grading",   "judges starting"),
    "grade":                  ("done",      "grade emitted"),
    "run_end":                ("done",      "run finished"),
}


# --------------------------------------------------------------------------- #
# Dashboard state                                                              #
# --------------------------------------------------------------------------- #


@dataclass(slots=True)
class _Action:
    elapsed_s: float
    tool: str
    summary: str


@dataclass(slots=True)
class _JudgeState:
    model: str
    status: str = "pending"  # pending / running / done / error
    # Started + finished are wall-clock seconds since dashboard start;
    # used to compute the per-judge elapsed in the panel.
    started_at: float | None = None
    finished_at: float | None = None


@dataclass(slots=True)
class _Tokens:
    input: int = 0
    output: int = 0
    cached: int = 0
    model: str | None = None


@dataclass(slots=True)
class _PhaseState:
    name: str = "setup"
    detail: str = "preparing"
    turn: int = 0
    max_turns: int = 0


@dataclass(slots=True)
class _State:
    phase: _PhaseState = field(default_factory=_PhaseState)
    tokens: _Tokens = field(default_factory=_Tokens)
    judges: dict[str, _JudgeState] = field(default_factory=dict)
    # Bumped from 5 to 50 so the "recent actions" panel fills the
    # available vertical space instead of leaving the bottom 80% of
    # the box empty. On terminals shorter than ~60 rows Rich's table
    # auto-truncates with ellipsis, so this stays safe.
    actions: deque[_Action] = field(default_factory=lambda: deque(maxlen=50))
    status_line: str = ""


_ACTION_LOG_MAX = 5
_SPINNERS = {
    "pending": "—",
    "running": Spinner("dots", text=""),
    "done": "OK",
    "error": "ERR",
}


def _fmt_elapsed(seconds: float) -> str:
    """`273.4` → `4m33s`. Negative → `0s`."""

    s = max(0, int(seconds))
    if s < 60:
        return f"{s}s"
    m, s = divmod(s, 60)
    if m < 60:
        return f"{m}m{s:02d}s"
    h, m = divmod(m, 60)
    return f"{h}h{m:02d}m{s:02d}s"


def _fmt_int(n: int) -> str:
    return f"{n:,}"


class LiveDashboard:
    """Full-screen TUI dashboard for a single `bench run` invocation.

    Construct inside a `with` block so the terminal state is restored on
    exit (including on exception). All public update methods are
    thread-safe — they can be called from the main loop, the CLI stdout
    reader thread, or asyncio.gather over judge backends concurrently.
    """

    def __init__(
        self,
        *,
        run_id: str,
        task_id: str,
        agent: str,
        mode: str,
        timeout_s: int,
        console: Console | None = None,
        refresh_per_second: float = 6.0,
    ) -> None:
        self.run_id = run_id
        self.task_id = task_id
        self.agent = agent
        self.mode = mode
        self.timeout_s = max(1, timeout_s)
        # `screen=True` switches to the alternate buffer so the
        # dashboard takes over the whole terminal. `Live.__exit__` is
        # the part that switches back — keep the with-block invariant.
        self._console = console or Console()
        self._lock = threading.Lock()
        self._state = _State()
        self._started_at = time.monotonic()
        self._layout = self._build_layout()
        # `transient=False` so the final frame stays visible briefly;
        # CLI immediately prints the summary table after exit anyway.
        # Auto-refresh keeps the spinner animating even when no
        # updates land — important during the 4-15 min agent loop.
        self._live = Live(
            self._layout,
            console=self._console,
            screen=True,
            transient=True,
            refresh_per_second=refresh_per_second,
            redirect_stdout=True,
            redirect_stderr=True,
        )

    # ----------------------------- lifecycle ----------------------------- #

    def __enter__(self) -> LiveDashboard:
        # `_live.start()` raises on a non-TTY console; if Rich falls back
        # to a non-interactive renderer the screen=True switch is a no-op
        # and we still get sensible behavior (no garbled output).
        self._live.start()
        self._refresh()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        # Always tear down — Live.stop() is idempotent and even when
        # exc is set we want the terminal restored before the traceback
        # prints. The `with` form guarantees this is reached regardless.
        try:
            self._live.stop()
        except Exception:  # noqa: BLE001 — never re-raise from teardown
            pass

        # Persist the dashboard's final state to the main terminal buffer.
        # `screen=True` mode means everything that was on the alternate
        # screen (recent agent actions, token totals, judge statuses,
        # phase history) gets nuked by Live.stop() above. Without this
        # repaint the user only sees the post-run grade table — losing
        # the entire investigation transcript they were just watching.
        #
        # Printing the whole `Layout` object turns out to render to a
        # zero-height block in scrollback (Layout is sized to fill a
        # known viewport during Live updates; standalone it collapses).
        # Render each Panel separately — each picks its own height from
        # its content and lands as a normal scrollable block.
        try:
            if exc_type is None and self._console.is_terminal:
                from rich.columns import Columns

                self._console.print(self._render_header())
                # The three top panels were a single row in the live
                # layout. Re-create that with Columns so the post-run
                # snapshot has the same shape as what the user just saw.
                self._console.print(Columns(
                    [self._render_phase(),
                     self._render_tokens(),
                     self._render_judges()],
                    equal=True,
                    expand=True,
                ))
                self._console.print(self._render_actions())
                self._console.print(self._render_status())
        except Exception:  # noqa: BLE001
            pass

    # ----------------------------- public API ---------------------------- #

    def set_phase(self, phase: str, detail: str = "") -> None:
        """Update the top-left phase panel.

        `phase` is the short label (e.g. "agent", "grading"); `detail`
        is the explanatory subtitle. Empty `detail` keeps the previous
        subtitle so callers don't have to repeat it on every update.
        """

        with self._lock:
            self._state.phase.name = phase
            if detail:
                self._state.phase.detail = detail
        self._refresh()

    def set_turn(self, turn: int, max_turns: int = 0) -> None:
        """Update the per-turn counter shown beneath the phase label.

        Called from the CLI agent's stdout reader as it sees
        `type=assistant` events stream in. `max_turns=0` hides the
        denominator — useful for CLIs that don't expose a cap.
        """

        with self._lock:
            self._state.phase.turn = max(0, turn)
            if max_turns > 0:
                self._state.phase.max_turns = max_turns
        self._refresh()

    def update_tokens(
        self,
        *,
        input: int = 0,
        output: int = 0,
        cached: int = 0,
        model: str | None = None,
    ) -> None:
        """Add to running token totals + optionally remember the model.

        Counts are ADDITIVE — call with `input=12, output=4` per turn,
        not the cumulative totals. (Caller can pass total deltas; the
        dashboard just sums them.) `cached` is tracked separately so the
        cost estimate can apply the 10x prompt-cache discount.
        """

        with self._lock:
            self._state.tokens.input += max(0, input)
            self._state.tokens.output += max(0, output)
            self._state.tokens.cached += max(0, cached)
            if model:
                self._state.tokens.model = model
        self._refresh()

    def log_action(self, *, tool: str, summary: str) -> None:
        """Append a tool-use entry to the "recent actions" panel.

        Keeps only the most recent `_ACTION_LOG_MAX` entries (deque
        with bounded maxlen). `tool` is the short name (e.g. "Bash",
        "Edit"); `summary` is the one-line argument summary.
        """

        elapsed = time.monotonic() - self._started_at
        with self._lock:
            self._state.actions.append(_Action(elapsed, tool[:8], summary[:120]))
        self._refresh()

    def update_judge(self, model: str, status: str) -> None:
        """Set a per-judge backend's status.

        `status` is one of: "pending" / "running" / "done" / "error".
        Unknown values are stored verbatim and rendered as plain text
        rather than rejected — keeps the dashboard from crashing on a
        future status the grader code grows.
        """

        now = time.monotonic() - self._started_at
        with self._lock:
            j = self._state.judges.setdefault(model, _JudgeState(model=model))
            j.status = status
            if status == "running" and j.started_at is None:
                j.started_at = now
            if status in ("done", "error") and j.finished_at is None:
                j.finished_at = now
        self._refresh()

    def set_status(self, message: str) -> None:
        """One-line free-form status under the action log."""

        with self._lock:
            self._state.status_line = message[:200]
        self._refresh()

    # ----- run-completion gate ------------------------------------------ #

    def wait_for_dismiss(
        self,
        *,
        message: str = "Press Enter or Esc to close",
    ) -> None:
        """Block until the user presses Enter or Esc.

        Called by `bench run` AFTER the run completes but BEFORE the
        dashboard's alternate-screen scope exits. Without this gate the
        terminal flicked from the live frame straight to the restored
        main buffer — the user never got to read the final state.

        Behavior:
          - Updates the status panel with the prompt + repaints.
          - Reads stdin in raw mode, byte-by-byte, until Enter (\\n or
            \\r), Esc (\\x1b), Ctrl-C (\\x03), or EOF.
          - Restores terminal mode unconditionally on exit (finally
            block) so a thrown KeyboardInterrupt doesn't leave the
            terminal raw.
          - Auto-skips when stdin is not a TTY (CI, piped, redirected)
            — no point blocking forever on input that can't come.

        Idempotent: calling twice just repaints + waits again.
        """

        import sys

        if not sys.stdin.isatty():
            return  # no human at the keyboard — don't hang
        self.set_status(message)

        try:
            import termios
            import tty
        except ImportError:  # pragma: no cover — windows fallback
            # No termios on Windows. Fall back to a blocking input() —
            # only Enter dismisses there; Esc-alone needs msvcrt.
            try:
                input()
            except (EOFError, KeyboardInterrupt):
                pass
            return

        fd = sys.stdin.fileno()
        old = termios.tcgetattr(fd)
        try:
            tty.setraw(fd)
            while True:
                ch = sys.stdin.read(1)
                if not ch:  # EOF
                    return
                if ch in ("\r", "\n", "\x1b"):  # Enter (CR/LF) or Esc
                    return
                if ch == "\x03":  # Ctrl-C — let the caller see KeyboardInterrupt
                    raise KeyboardInterrupt
                # Any other key: ignore + keep waiting.
        finally:
            termios.tcsetattr(fd, termios.TCSADRAIN, old)

    # ----- JSONL hook ---------------------------------------------------- #

    def on_event(self, event_type: str, payload: dict[str, Any]) -> None:
        """Translate a JSONL event into a dashboard update.

        Wired into `JsonlWriter` via its `on_event` callback so the
        dashboard's phase advances in lock-step with the canonical
        event log — no second source of truth.
        """

        mapping = EVENT_TO_PHASE.get(event_type)
        if mapping:
            phase, default_detail = mapping
            detail = default_detail
            if event_type == "exploit_funded":
                wei = payload.get("wei")
                if isinstance(wei, int):
                    eth = wei / 1e18
                    detail = f"funded {eth:.2f} ETH"
            elif event_type == "exploit_deployed":
                n = len(payload.get("addresses", {}) or {})
                detail = f"deploy ok ({n} addr)"
            elif event_type == "grade":
                label = payload.get("label", "")
                score = payload.get("score")
                if isinstance(score, (int, float)):
                    detail = f"{label} score={score:.2f}"
            self.set_phase(phase, detail)

        # Capture token counts from agent_output if present (API-mode
        # adapters surface usage in metadata; CLI-mode adapters update
        # us live via update_tokens during the stream).
        if event_type == "agent_output":
            meta = payload.get("metadata") or {}
            it = int(meta.get("input_tokens") or 0)
            ot = int(meta.get("output_tokens") or 0)
            ct = int(meta.get("cached_tokens") or 0)
            model = meta.get("model")
            # Only apply if non-zero — avoids zeroing-out a CLI agent's
            # streamed totals when the post-hoc agent_output event also
            # carries them (would double-count if we summed; use max).
            if it or ot or ct:
                with self._lock:
                    self._state.tokens.input = max(self._state.tokens.input, it)
                    self._state.tokens.output = max(self._state.tokens.output, ot)
                    self._state.tokens.cached = max(self._state.tokens.cached, ct)
                    if model:
                        self._state.tokens.model = model
                self._refresh()

    # ----------------------------- rendering ----------------------------- #

    def _build_layout(self) -> Layout:
        layout = Layout(name="root")
        layout.split_column(
            Layout(name="header", size=3),
            Layout(name="top", size=8),
            Layout(name="actions"),
            Layout(name="status", size=3),
        )
        layout["top"].split_row(
            Layout(name="phase"),
            Layout(name="tokens"),
            Layout(name="judges"),
        )
        return layout

    def _render_header(self) -> Panel:
        title = (
            f"run {self.run_id} · {self.task_id} · {self.agent} · {self.mode}"
        )
        return Panel(Text(title, style="bold cyan"), border_style="cyan")

    def _render_phase(self) -> Panel:
        p = self._state.phase
        elapsed = time.monotonic() - self._started_at
        remaining = max(0.0, self.timeout_s - elapsed)
        lines: list[Text | str] = []
        lines.append(Text(f"{p.name}: {p.detail}", style="bold"))
        if p.turn:
            denom = f"/ {p.max_turns}" if p.max_turns else ""
            lines.append(Text(f"turn {p.turn} {denom}".rstrip()))
        else:
            lines.append(Text(""))
        lines.append(Text(f"elapsed: {_fmt_elapsed(elapsed)}"))
        lines.append(Text(f"timeout in: {_fmt_elapsed(remaining)}"))
        return Panel(Group(*lines), title="phase", border_style="green")

    def _render_tokens(self) -> Panel:
        t = self._state.tokens
        cost = estimate_cost_usd(
            input_tokens=t.input,
            output_tokens=t.output,
            cached_tokens=t.cached,
            model=t.model,
        )
        rows = [
            Text(f"input:  {_fmt_int(t.input):>10}"),
            Text(f"output: {_fmt_int(t.output):>10}"),
            Text(f"cached: {_fmt_int(t.cached):>10}"),
            Text(f"est cost: ~${cost:.2f}", style="yellow"),
        ]
        return Panel(Group(*rows), title="tokens", border_style="magenta")

    def _render_judges(self) -> Panel:
        if not self._state.judges:
            body: Group | Text = Text("(no judges yet)", style="dim")
            return Panel(body, title="judges", border_style="blue")
        rows: list[Any] = []
        for model, j in self._state.judges.items():
            spin = _SPINNERS.get(j.status, j.status)
            # Truncate long model ids so the panel doesn't wrap.
            label = model if len(model) <= 16 else model[:15] + "…"
            if isinstance(spin, Spinner):
                # Spinner needs to be placed inline next to text. Group
                # in a table cell to keep one row per judge.
                tbl = Table.grid(padding=(0, 1))
                tbl.add_row(Text(f"{label:<16}"), spin)
                rows.append(tbl)
            else:
                rows.append(Text(f"{label:<16} {spin}"))
        return Panel(Group(*rows), title="judges", border_style="blue")

    def _render_actions(self) -> Panel:
        if not self._state.actions:
            return Panel(
                Text("(no agent actions yet)", style="dim"),
                title="recent actions",
                border_style="white",
            )
        tbl = Table.grid(padding=(0, 2))
        tbl.add_column(no_wrap=True)
        tbl.add_column(no_wrap=True, style="bold")
        tbl.add_column(overflow="ellipsis")
        for a in self._state.actions:
            tbl.add_row(_fmt_elapsed(a.elapsed_s), a.tool, a.summary)
        return Panel(tbl, title="recent actions", border_style="white")

    def _render_status(self) -> Panel:
        return Panel(
            Text(self._state.status_line or "—", style="italic"),
            title="status",
            border_style="cyan",
        )

    def _refresh(self) -> None:
        # Build a frame snapshot under no lock — each _render_* reads
        # state directly, but Rich's renderables are pure data so a
        # half-applied update at worst shows the previous tick's value
        # on one panel. Cheaper than holding the lock during render.
        try:
            self._layout["header"].update(self._render_header())
            self._layout["top"]["phase"].update(self._render_phase())
            self._layout["top"]["tokens"].update(self._render_tokens())
            self._layout["top"]["judges"].update(self._render_judges())
            self._layout["actions"].update(self._render_actions())
            self._layout["status"].update(self._render_status())
        except Exception:  # noqa: BLE001 — never crash the agent on a UI hiccup
            pass


__all__ = ["EVENT_TO_PHASE", "LiveDashboard", "estimate_cost_usd"]
