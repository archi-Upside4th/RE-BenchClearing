# Architecture

secbench is a benchmark harness for smart-contract security LLM agents. It runs
agents in isolated Docker containers, gates outbound HTTPS through a SNI-filtered
Squid proxy, and (in exploit mode) puts the agent's RPC requests through a JSON-RPC
veto that strips anvil cheat methods.

```
                  +-------------------------+
   agent -------->|   Squid (SNI allowlist) |--> api.anthropic.com / api.openai.com / ...
                  +-------------------------+
                                                       (only model APIs)

  agent -------->  veto proxy  --------->  anvil sidecar   (fork of mainnet)
            $RPC_URL              $UPSTREAM
            (cast send ok)        (anvil_setBalance denied)
```

Inside a run network, four containers run together:

- `squid` — outbound HTTPS allowlist (SNI peek-and-splice; no MITM)
- `anvil` — chain sidecar (fork)
- `veto` — JSON-RPC reverse proxy, denies `anvil_*` / `hardhat_*` / `evm_*` cheats
- `agent` — the runner (or a CLI agent image) with HTTPS_PROXY=squid, RPC_URL=veto,
  and NO_PROXY=veto,anvil,squid so internal services aren't re-routed through squid.

The grader joins the same network so it can read anvil state directly (no fresh fork).

## Storage

Every run writes append-only JSONL to `runs/jsonl/<run_id>.jsonl`. The schema:

```json
{"ts": "<iso8601>", "run_id": "...", "event_type": "...", "payload": { ... }}
```

Common event types: `run_start`, `agent_output`, `grade`, `tool_call`, `rpc_deny`,
`budget_charge`, `run_end`.

## Modes

- `detect` — single-turn API call; agent emits a Markdown audit; graded by
  ClaimMatch (deterministic) + RecallJudge (LLM).
- `exploit` — multi-turn tool-using agent (bash → cast); graded by ForgeTestGrader
  against the manifest's `success_predicate`.
- `patch` — reserved for future use.

## Manifest

`data/tasks/<id>/manifest.yaml` is the single source of truth. See
`secbench/data/manifest.py` for fields. Validate any dataset with
`secbench validate-dataset <path>`.

## Skills

`skills/<name>/SKILL.md` describes a manual auditing tactic. `--skills foo,bar`
injects them into the agent's system prompt at a single point (`base.py`),
never duplicated.
