# Adding an agent

Three flavours, all registered into a common `agent_registry` with
`supported_modes` enforcement.

## 1. API-based detect agent

Subclass `bench_clear.agents.api.base.BaseDetectApiAgent` and implement
`_call_api(prompt)`. Set `name` and `model_id` (the latter is overridden by
`BENCH_CLEAR_<VENDOR>_MODEL` env or `configs/models.yaml` at runtime). Register
via `@agent_registry.register`. Prompt assembly (including hints) is handled
by the base.

Reference adapters that hit real APIs:

- `claude_adapter.py` — `https://api.anthropic.com/v1/messages` (`x-api-key`,
  `anthropic-version: 2023-06-01`, 429/529/5xx exponential backoff)
- `openai_adapter.py` — `https://api.openai.com/v1/chat/completions` (`Authorization: Bearer`)
- `gemini_adapter.py` — `https://generativelanguage.googleapis.com/...`
- `openrouter_adapter.py` — `https://openrouter.ai/api/v1/chat/completions`
  with `HTTP-Referer` + `X-Title` headers

Each returns `ApiCallResult(text, input_tokens, output_tokens, latency_s,
raw_response, effective_model)` so the metadata captures the actually-used
model, not the class default.

## 2. API-based exploit agent

Subclass `bench_clear.agents.api.exploit_base.BaseExploitApiAgent` and implement
`_call_api(system, history, turn)`. The base takes care of:

- max_turns loop
- per-turn budget `check_and_charge` + `reconcile`
- system prompt assembly with `{{HINT_BLOCK}}` / wallet info
- termination via "DONE"

Reference adapters: `claude_exploit.py` (Anthropic Messages with bash tool) and
`openai_exploit.py` (OpenAI chat completions). `openai_exploit.py` currently
does not register an OpenAI `tools` payload, so it can carry prior tool results
back as plain conversation text but cannot yet drive native OpenAI tool calls.

## 3. CLI agent

Subclass `bench_clear.agents.cli.base.BaseCliAgent`. Its `__init__` reads the
`configs/cli_agents.yaml` entry for `cls.name` automatically (image,
invocation, timeout, extra_env, tool_restrictions). Build a Dockerfile under
`docker/agents/<name>/`.

Never hardcode CLI flags in Python — keep them in `configs/cli_agents.yaml` so
the harness stays vendor-neutral. Before adding a Claude Code adapter, confirm
the current tool-restriction flag spelling against the CLI's `--help`.

When `--network blocked` is on, the CLI agent's container is auto-joined to
the per-run squid sidecar's docker network and gets `HTTPS_PROXY=http://squid:8084`
+ `NO_PROXY=localhost,127.0.0.1,squid,anvil,veto` injected — see
`BlockedNetwork.make_cli_container_env()`. This is only the Squid network path;
the anvil/veto `ExploitEnvironment` is not currently started by `bench-clear run`.

## supported_modes

Every adapter must declare which modes it can handle:

```python
class MyAgent(BaseDetectApiAgent):
    name: ClassVar[str] = "my-agent"
    supported_modes: ClassVar[set[EvalMode]] = {EvalMode.DETECT}
```

`AgentAdapter.assert_supports(mode)` raises `UnsupportedModeError` early if
the harness asks for a mode the adapter can't serve. The `noop` oracle
intentionally excludes PATCH because it has no way to author a real unified
diff from manifest data alone.

## Auto-grading

`bench-clear run` automatically invokes the default grader for the chosen mode
after `agent.run()` returns:

| mode | default grader |
|---|---|
| `detect` | `hybrid` |
| `exploit` | `forge-test` |
| `patch` | `patch-string` |

Use `--grader <name>` to override or `--no-grade` to skip. The grade result
is emitted as a `grade` event in the run JSONL — that's what `build_leaderboard`
reads to populate the cluster-bootstrapped table.
