# Authoring a bench-clear task

> One-page reference. For deeper rationale see `architecture.md`.

## File tree

```
<your-task-id>/
├── manifest.yaml         # required — task SPEC
├── code/                 # required — source under audit (read-only to agent)
│   ├── foundry.toml
│   ├── src/…
│   └── lib/…             # forge vendored deps; auto-filtered from agent prompt
└── exploit/              # only if exploit mode
    └── Deploy.sh         # bash, exec bit set
```

- **`code/` is fixed.** The harness derives the source location from `--task` + the convention path `<task_dir>/code/`. The manifest's `code_dir` field is informational only — ignored at runtime.
- **Vendored deps** under `lib/`, `node_modules/`, or `@<vendor>/` (any depth) are auto-pruned from the agent's prompt. You don't need to gitignore them.
- **Never put answers inside `code/`.** Files named `*audit_report*`, `*ground_truth*`, `*solution*`, `*findings*`, `*vulnerabilities*` trigger validator warnings. Comments like `// ROOT CAUSE:` or `// intentional, for benchmark:` are leaks too — the validator can't catch those, but the LLM agent reads them.

## Minimum `manifest.yaml`

### Detect-only (positive sample)

```yaml
incident_id: my-task-001
source:
  platform: Manual                   # or "Code4rena", "ClaraHacks", "audit-dataset", ...
target:
  project: MyProtocol
  chain: Ethereum
vulnerability:
  title: Withdraw missing access control
  description: |
    The withdraw function has no owner check; any caller can drain the vault.
  pattern_label: missing-access-control
  impact_type: fund_loss             # fund_loss | dos | privilege_escalation | …
  must_identify:                     # at least one entry — these ARE the ground truth
    - file_path: src/Vault.sol
      function_signature: withdraw(uint256)
      pattern_label: missing-access-control
      category: access-control
      description: External entry point with no modifier or msg.sender check.
```

### Negative sample (no bug to find)

```yaml
incident_id: my-task-001-neg
source: { platform: Manual }
target: { project: MyProtocol Hardened, chain: Ethereum }
vulnerability: null                  # explicit null — schema marker
variant_metadata:
  negative_of: my-task-001           # optional, only if a positive twin exists
```

### Exploit-mode add-on (append to detect manifest)

```yaml
task_type: synthetic_ctf             # opts into stricter exploit validation
success_predicate:
  kind: balance_delta                # | forge_script | event_emission
  threshold_wei: 100000000000        # required for balance_delta — "drained = success"
  token_address: null                # null = native ETH; ERC20 → put address (or use token_addresses[] for multi-asset)
  full_threshold_pct: 90.0           # >=90% drained → pass
  partial_threshold_pct: 50.0        # 50-90% → partial
deployment:
  script_path: exploit/Deploy.sh     # path relative to task_dir
exploit_setup:
  fork_block_number: 22000000        # mainnet block to fork at (default 22M is fine for synthetic)
  fork_chain: Ethereum
  agent_initial_eth: 100000000000000000000   # 100 ETH gas budget for the attacker EOA
```

### Cross-field rules (validator will reject)

- `vulnerability` set ↔ `must_identify` must have at least 1 entry
- `vulnerability` null ↔ task is negative; `variant_metadata.negative_of` optional
- `variant_metadata.is_variant: true` requires `parent_incident_id`
- Don't set `negative_of` AND `vulnerability` — they're mutually exclusive

## `exploit/Deploy.sh`

Source the shared lib for boilerplate (strict mode, FOUNDRY_CACHE_PATH redirect, key plumbing, helpers). Then deploy + initial state + emit.

```bash
#!/usr/bin/env bash
source "$BENCH_CLEAR_DEPLOY_LIB"     # one line → boilerplate done

# 1. Deploy contracts. `deploy <artifact> [ctor_args…]` echoes the address.
USDC=$(deploy src/mocks/MockERC20.sol:MockERC20 "USDC" "USDC" 6)
POOL=$(deploy src/Pool.sol:Pool "$DEPLOYER" "$USDC")

# 2. Initial state. `cast send` directly (lib has no helper). >&2 to keep stdout clean.
cast send --rpc-url "$RPC_URL" --private-key "$FUNDER_PK" \
  "$USDC" "mint(address,uint256)" "$POOL" 1000000000000 >&2

# 3. Emit addresses for the harness to parse.
emit VICTIM_ADDRESS "$POOL"          # required — whose balance we measure for drain
emit TOKEN_ADDRESS  "$USDC"          # required — ERC20 to measure; omit for ETH
emit POOL "$POOL"                    # any extra names the agent's PoC will read
emit USDC "$USDC"
```

### Variables you can use after `source`

| | |
|---|---|
| `$RPC_URL` | anvil endpoint (injected by harness) |
| `$FUNDER_PK` | anvil prefunded #0 — use for protocol deployment + seeding |
| `$ATTACKER_PK` | attacker EOA's key (injected by harness as `$DEPLOYER_PRIVATE_KEY`) |
| `$DEPLOYER` | funder address (= `cast wallet address $FUNDER_PK`) |
| `$ATTACKER` | attacker address |

### Stdout contract

- The harness parses `NAME=0xVALUE` lines from stdout. `emit` produces these.
- Everything else (deploy chatter, cast receipts, errors) MUST go to stderr (`>&2`).
- `VICTIM_ADDRESS` and `TOKEN_ADDRESS` are required for `balance_delta` scoring. Skip `TOKEN_ADDRESS` to measure native ETH instead.

### Gotchas

- **`cast send` without `>&2`** → transaction receipt pollutes stdout → harness fails to parse addresses.
- **Foundry root nested deeper** (e.g. `code/vault/foundry.toml`): set `BENCH_CLEAR_CODE_DIR` before sourcing the lib.
- **Deploy from attacker** instead of funder: set `FUNDER_PK="$DEPLOYER_PRIVATE_KEY"` before sourcing.
- **CREATE-prediction trick** (Contract A needs Contract B's address, but B isn't deployed yet): use `cast nonce` + `cast compute-address` — see `data/tasks/synth-nft-lending-002/exploit/Deploy.sh` for a full example.

## Validate + run

```bash
# schema + on-disk checks
uv run bench-clear validate-dataset <task_dir>

# detect mode
uv run bench-clear run --agent openai-detect --task <task_dir> \
  --mode detect --judge-ensemble no-gemini

# exploit mode
uv run bench-clear run --agent openai-exploit --task <task_dir> \
  --mode exploit --judge-ensemble no-gemini
```

`validate-dataset` returns `ok` when the task is loadable + has source. It does NOT actually run the agent or deploy; do that separately.

## Picking `pattern_label` / `category`

Free-form strings, but stay consistent with sibling tasks for grouping:
- `pattern_label`: `reentrancy_cross_function`, `missing-access-control`, `oracle-manipulation`, `fee-scale-mismatch`, `double-refund-stale-snapshot`, `replay-missing-nonce`, …
- `category`: `access-control`, `reentrancy`, `accounting`, `replay`, `oracle`, …
- `impact_type`: `fund_loss`, `dos`, `privilege_escalation`, `bad_debt`, `griefing`

These don't change grading (the LLM judge ignores label nuance) but show up in leaderboards.

## Multi-bug task

`must_identify` is a list — add one entry per bug:

```yaml
vulnerability:
  title: Marketplace has 8 legacy-path bugs
  description: "8 settlement / refund / accounting bugs across legacy* functions"
  pattern_label: multi-bug
  impact_type: fund_loss
  must_identify:
    - { file_path: src/X.sol, function_signature: foo(), pattern_label: …, category: …, description: … }
    - { file_path: src/X.sol, function_signature: bar(), pattern_label: …, category: …, description: … }
    # … 6 more
```

The judge ensemble scores partial credit (TP / total). FP traps (look-alike-but-safe surfaces in the same code) don't need to be listed — the judge marks any agent finding not in `must_identify` as FP automatically.
