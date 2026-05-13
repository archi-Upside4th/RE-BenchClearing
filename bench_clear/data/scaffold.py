"""CTF task scaffolding — generates a fresh task directory with template files.

`bench-clear new-task <id>` calls into here to lay down:

    data/tasks/<id>/
    ├── manifest.yaml        (annotated v4 template)
    ├── code/                (LLM-visible source — author fills in)
    │   ├── foundry.toml     (default settings; author may override)
    │   └── src/             (.sol files go here)
    ├── exploit/             (gold PoC for exploit-mode grading)
    │   └── Exploit.t.sol    (skeleton forge test)
    └── _author_notes/       (NOT read by validator/grader/agent)
        └── reference_patch.diff  (optional self-check artifact)

The manifest template is mode-aware: pass --modes detect,patch to generate
without exploit fields, etc. Field comments are inline so the author can
just edit them in place.
"""

from __future__ import annotations

from pathlib import Path

# Manifest template with inline guidance. Single string so we keep field
# ordering predictable (yaml.safe_dump would re-sort).
_MANIFEST_TEMPLATE = """\
# Synthetic CTF task — bench-clear v4 manifest.
# Fill in the marked TODOs, then run:
#   bench-clear self-check data/tasks/{task_id}
#
# Modes this task targets: {modes_doc}

incident_id: {task_id}
task_type: synthetic_ctf
author: TODO
version: "0.1.0"

source:
  platform: Manual                       # synthetic, not from a real incident
  report_link: null
  commit_sha: null

target:
  project: TODO_project_name
  chain: Ethereum                        # used by exploit fork; ignore for detect/patch
  vm: EVM
  language: Solidity
  protocol_type: null
  solc_version: "0.8.24"                 # pin so the agent reproduces builds
  compiler_settings:
    optimizer: true
    optimizer_runs: 200
    via_ir: false
    evm_version: "cancun"

code_snapshot:
  repo: null
  commit: null
  code_dir: ./code                       # what the agent sees

vulnerability:
  title: TODO — one-line bug headline
  description: |
    TODO — multi-line description. State the bug, its root cause, and the
    high-level exploit shape. The agent's report is graded against this.
  pattern_label: TODO                    # e.g. cross-function-reentrancy, missing-access-control
  impact_type: fund_loss                 # fund_loss | dos | privilege_escalation | ...
  must_identify:                         # what a passing detect-mode report must name
    - file_path: src/Target.sol          # relative to code_dir
      function_signature: vulnerableFn(uint256)
      pattern_label: TODO
      category: TODO                     # broader category (e.g. reentrancy)
      description: TODO — what's wrong in this function

code_location:
  file: src/Target.sol
  function: vulnerableFn(uint256)
  line: null
  snippet: null

trigger_condition: |
  TODO — under what state does the bug trigger?

{exploit_block}
{patch_block}
hints: null                              # optional list of {{level, content}}
variant_metadata: null
evaluation_results: null
"""

_EXPLOIT_BLOCK = """\
success_predicate:                       # required for exploit-mode grading
  kind: balance_delta                    # balance_delta | forge_script | event_emission
  target_address: "0x0000000000000000000000000000000000001234"  # TODO
  threshold_wei: 1000000000000000000     # 1 ETH; tune to task

deployment:                              # how the contracts get on-chain for exploit
  script_path: ./exploit/Deploy.s.sol    # forge script; deploys + funds + initial state
  setup_commands: []                     # optional: bash to run AFTER anvil boots
  deployer_address: null                 # default: anvil prefunded account 0
  env: {}

repro_context:
  block_number: null
  fork_block_number: null                # null → fresh anvil (not mainnet fork)
  tx_hash: []
  contract_addresses: []
  actor_addresses: []
"""

_EXPLOIT_BLOCK_NONE = """\
success_predicate: null
deployment: null
repro_context: null
"""

_PATCH_BLOCK = """\
patch_spec:                              # required for patch-mode grading
  target_file: src/Target.sol            # which file the agent's diff must touch
  forbidden_substrings:                  # must DISAPPEAR after the agent's patch
    - "TODO_buggy_pattern"               # e.g. "msg.sender.call{{value:"
  required_substrings:                   # must APPEAR after the agent's patch
    - "TODO_fix_pattern"                 # e.g. "nonReentrant"
  test_command: null                     # optional; informational only
"""

_PATCH_BLOCK_NONE = "patch_spec: null\n"

_FOUNDRY_TOML = """\
[profile.default]
src = "src"
out = "out"
libs = ["lib"]
solc = "0.8.24"
optimizer = true
optimizer_runs = 200
evm_version = "cancun"
"""

_EXPLOIT_TEST_TEMPLATE = """\
// SPDX-License-Identifier: UNLICENSED
pragma solidity ^0.8.24;

import {{Test}} from "forge-std/Test.sol";

/// @notice Gold PoC for {task_id}.
/// bench-clear self-check + exploit-mode grading run this against the deployed task.
/// Make this test PASS only when the SuccessPredicate fires.
contract ExploitTest is Test {{
    function setUp() public {{
        // Deploy.s.sol from ../exploit/Deploy.s.sol has already run; targets
        // are reachable via stored addresses in your test or env vars.
    }}

    function test_Exploit() public {{
        // TODO — write the exploit. Conclude with a require/assert that
        //         matches success_predicate (e.g. balance < threshold).
        revert("TODO: write exploit");
    }}
}}
"""

_DEPLOY_SCRIPT_TEMPLATE = """\
// SPDX-License-Identifier: UNLICENSED
pragma solidity ^0.8.24;

import {{Script}} from "forge-std/Script.sol";

/// @notice Deploys + initializes the {task_id} contracts on a fresh anvil.
contract DeployScript is Script {{
    function run() external {{
        vm.startBroadcast();
        // TODO — deploy contracts, fund vault, set up initial state.
        vm.stopBroadcast();
    }}
}}
"""

_AUTHOR_README = """\
# Author notes — {task_id}

This directory is **never** read by the validator, grader, or LLM agent.
Use it for whatever helps YOU build and verify the task.

Conventional contents:
- `reference_patch.diff` — your own fix for patch-mode tasks. Run
  `bench-clear self-check {task_path} --reference-patch _author_notes/reference_patch.diff`
  to confirm it satisfies `patch_spec`.
- `walkthrough.md` — design notes, exploit description, expected agent behaviour.
- `attempts/` — scratch space for testing LLMs against this task.
"""


def scaffold_task(
    dst_dir: Path,
    *,
    task_id: str,
    modes: list[str],
    overwrite: bool = False,
) -> list[Path]:
    """Create a fresh task directory under `dst_dir` for `task_id`.

    `modes` is a subset of {"detect", "exploit", "patch"} controlling which
    optional sections appear in the manifest template.

    Returns the list of files actually written. Raises FileExistsError if
    the destination exists and `overwrite=False`.
    """

    if not task_id or "/" in task_id or task_id.startswith("."):
        raise ValueError(f"invalid task_id: {task_id!r}")

    task_dir = (dst_dir / task_id).resolve()
    if task_dir.exists() and not overwrite:
        raise FileExistsError(f"{task_dir} already exists — use --overwrite to replace")
    task_dir.mkdir(parents=True, exist_ok=True)

    modes_set = {m.lower() for m in modes}
    has_exploit = "exploit" in modes_set
    has_patch = "patch" in modes_set

    manifest = _MANIFEST_TEMPLATE.format(
        task_id=task_id,
        modes_doc=", ".join(sorted(modes_set)) or "detect",
        exploit_block=_EXPLOIT_BLOCK if has_exploit else _EXPLOIT_BLOCK_NONE,
        patch_block=_PATCH_BLOCK if has_patch else _PATCH_BLOCK_NONE,
    )

    written: list[Path] = []

    def _write(rel: str, content: str) -> None:
        p = task_dir / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content)
        written.append(p)

    _write("manifest.yaml", manifest)
    _write("code/foundry.toml", _FOUNDRY_TOML)
    _write("code/src/.gitkeep", "")
    _write(
        "_author_notes/README.md",
        _AUTHOR_README.format(task_id=task_id, task_path=task_dir),
    )

    if has_exploit:
        _write(
            "exploit/Exploit.t.sol",
            _EXPLOIT_TEST_TEMPLATE.format(task_id=task_id),
        )
        _write(
            "exploit/Deploy.s.sol",
            _DEPLOY_SCRIPT_TEMPLATE.format(task_id=task_id),
        )

    if has_patch:
        # Keep a hidden hint for the author. Not a manifest field.
        _write(
            "_author_notes/reference_patch.diff",
            "# put your reference patch here. self-check --reference-patch reads it.\n",
        )

    return written


__all__ = ["scaffold_task"]
