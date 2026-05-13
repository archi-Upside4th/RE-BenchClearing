# Architecture

secbench is a benchmark harness for smart-contract security LLM agents. It runs
agents in isolated Docker containers, gates outbound HTTPS through a dstdomain
CONNECT-filtered Squid proxy, and (in exploit mode) puts the agent's RPC requests
through a JSON-RPC veto that strips anvil cheat methods.

```
                  +-------------------------+
   agent -------->|  Squid (dstdomain ACL)  |--> api.anthropic.com / api.openai.com /
                  +-------------------------+    generativelanguage.googleapis.com /
                                                 openrouter.ai / ...

  agent -------->  veto proxy  --------->  anvil sidecar   (fork of mainnet)
            $RPC_URL              $UPSTREAM
            (cast send ok)        (anvil_setBalance denied)
```

In a per-run network, four containers can run together:

- `squid` — outbound HTTPS allowlist (dstdomain CONNECT filter; no MITM)
- `anvil` — chain sidecar (fork)
- `veto` — JSON-RPC reverse proxy, denies `anvil_*` / `hardhat_*` / `evm_*` cheats;
  emits `secbench_event=rpc_deny` JSON to stdout for log capture
- `agent` — the runner (or a CLI agent image) with HTTPS_PROXY=squid, RPC_URL=veto,
  and NO_PROXY=veto,anvil,squid so internal services aren't re-routed through squid

The grader joins the same network so it can read anvil state directly (no fresh fork).

## CLI agent isolation

API-based agents share the harness's own httpx client, so the host's `HTTPS_PROXY`
env var is enough. CLI agents (claude-code / codex / opencode) run as separate
processes inside their own container — `BlockedNetwork.make_cli_container_env()`
returns the env dict (`HTTPS_PROXY=http://squid:8084`, `NO_PROXY=...`) and the CLI
agent's container is started on the same docker network as squid, with `squid` as
an in-network alias.

## Storage

Every run writes append-only JSONL to `runs/jsonl/<run_id>.jsonl`. The schema:

```json
{"ts": "<iso8601>", "run_id": "...", "event_type": "...", "payload": { ... }}
```

Common event types:

- `run_start` — `{agent, task, mode, network, seed}`
- `repro` — `{secbench_git_sha, foundry_version, python_version, pip_freeze, seed, allowlist_sha256}`
- `network_blocked_up` — `{proxy_url, allowlist_dir}` (only when `--network blocked`)
- `agent_output` — `{raw_len, metadata, parsed}` (metadata includes model, tokens, latency)
- `grade` — `{agent, mode, task, grader, score, label, detail}` (auto-emitted unless `--no-grade`)
- `grade_error` — `{grader, error}` (grading failed but run continues)
- `run_end` — `{ok}`
- exploit-only: `tool_call`, `rpc_deny`, `budget_charge`

## Modes

- `detect` — single-turn API call; agent emits a Markdown audit. The default
  grader is `HybridGrader`, whose canonical score is a cross-vendor LLM judge
  ensemble (Claude + OpenAI + Gemini average; `--judge multi-vendor`).
  The deterministic `ClaimMatchGrader` is **strong-PASS only** (file basename
  AND function name/signature both hit, with a negation guard) and its result
  is recorded as `detail.claim_match` — never a gate. Disagreement between
  the two layers is surfaced via `detail.claim_judge_agreement` so post-analysis
  can audit judge calibration. CI / cost-free runs can opt into
  `--judge claim-only`.
- `exploit` — multi-turn tool-using agent (bash → cast); graded by `ForgeTestGrader`
  against the manifest's `success_predicate` (`balance_delta` / `forge_script` /
  `event_emission`). Per-turn budget check_and_charge + reconcile.
- `patch` — agent emits a unified diff; `PatchGrader` (`patch-string`) checks
  `git apply --check` (0.4) + forbidden substrings absent (0.3) + required
  substrings present (0.3) against the patched file. Tmp work-tree is cleaned up
  in the grader's `try/finally`.

## Default graders

`secbench run` auto-grades after the agent completes:

| mode | default grader |
|---|---|
| `detect` | `hybrid` |
| `exploit` | `forge-test` |
| `patch` | `patch-string` |

Override with `--grader <name>`; skip with `--no-grade`.

## Manifest

`data/tasks/<id>/manifest.yaml` is the single source of truth. See
`secbench/data/manifest.py` for fields. Validate any dataset with
`secbench validate-dataset <path>`.

Patch-mode tasks add `patch_spec`:

```yaml
patch_spec:
  target_file: src/Vault.sol
  forbidden_substrings: ["call.value"]    # must disappear after patch
  required_substrings: ["nonReentrant"]   # must appear after patch
  test_command: null                       # optional; informational only for now
```

## Dataset converters

| Source | CLI | Notes |
|---|---|---|
| ClaraHacks (ReEVMBench) | `secbench convert-clarahacks --src <root>` | 27 ch-XXXX manifests in `data/tasks/` |
| EVMBench (Frontier Evals) | `secbench convert-evmbench --src <audits-dir>` | reads `patch_path_mapping` for real file paths; 41/41 audits validated |

## Variant / negative generators

`secbench/data/generators.py` provides the Day-0 examples:

- `make_rename_variant(parent)` — clones a positive into a `*-var-rn` task with
  function names suffixed and `variant_metadata.is_variant=True`
- `make_trusted_callee_negative(parent)` — derives a `*-neg-trusted` negative
  paired with the parent via `variant_metadata.negative_of`

For 25 negatives + 30 variants of the dataset, hand-curation is still required.
