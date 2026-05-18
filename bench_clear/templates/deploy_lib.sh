# Shared boilerplate for task deployment scripts.
#
# Usage from a task's Deploy.sh:
#
#   #!/usr/bin/env bash
#   source "$BENCH_CLEAR_DEPLOY_LIB"
#
#   USDC=$(deploy src/mocks/MockERC20.sol:MockERC20 "USD Coin" "USDC" 6)
#   # ... task-specific deploys + cast send setup
#   emit VICTIM_ADDRESS "$LENDING_POOL"
#   emit TOKEN_ADDRESS "$USDC"
#
# The harness (bench_clear.modes.poc_runner._run_deployment and
# bench_clear.modes.exploit.run_deployment) sets BENCH_CLEAR_DEPLOY_LIB
# to the absolute path of this file before invoking the task script.
# Sourcing it pulls in:
#
#   * `set -euo pipefail` (strict mode — silent failures become loud)
#   * FOUNDRY_CACHE_PATH / FOUNDRY_OUT redirected to writable /tmp
#     paths so `forge build` doesn't EROFS against a read-only mount
#     of the task tree
#   * `cd` to the foundry project root (../code relative to the
#     script) so `forge create src/...` resolves
#   * One-shot `forge build` (silent, with verbose fallback on failure)
#   * FUNDER_PK / ATTACKER_PK / DEPLOYER / ATTACKER address resolution
#   * `deploy <artifact> [args…]` helper that wraps `forge create` and
#     parses the deployed address out of the stdout
#   * `emit <NAME> <VALUE>` helper that prints the harness-expected
#     `NAME=VALUE` line on stdout
#
# Tasks that need a non-default funder, a different code directory, or
# bespoke deploy logic can override the relevant variable BEFORE
# sourcing the lib (e.g. `BENCH_CLEAR_CODE_DIR=other-foundry-project`).

# --------------------------------------------------------------------- #
# Strict mode + cache redirection                                        #
# --------------------------------------------------------------------- #

set -euo pipefail

# Redirect forge's cache + out dirs to writable locations. The harness
# mounts task code read-only (/workspace/code or task_dir/code) so the
# default `./cache/` + `./out/` writes fail with EROFS. Both vars must
# be exported (so they reach every subsequent `forge create` / `forge
# build` invocation in this and child processes).
export FOUNDRY_CACHE_PATH="${FOUNDRY_CACHE_PATH:-/tmp/bench-clear-foundry-cache-$$}"
export FOUNDRY_OUT="${FOUNDRY_OUT:-/tmp/bench-clear-foundry-out-$$}"
mkdir -p "$FOUNDRY_CACHE_PATH" "$FOUNDRY_OUT"

# --------------------------------------------------------------------- #
# Project root                                                           #
# --------------------------------------------------------------------- #

# Resolve the foundry project root relative to the calling Deploy.sh.
# Convention: <task_dir>/exploit/Deploy.sh + <task_dir>/code/foundry.toml.
# Override by setting BENCH_CLEAR_CODE_DIR before sourcing (absolute or
# relative to the script).
if [ -z "${BENCH_CLEAR_CODE_DIR:-}" ]; then
  # BASH_SOURCE[1] is the calling Deploy.sh (BASH_SOURCE[0] is this lib).
  _BC_SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[1]}")" && pwd)"
  BENCH_CLEAR_CODE_DIR="$_BC_SCRIPT_DIR/../code"
fi
cd "$BENCH_CLEAR_CODE_DIR"

# --------------------------------------------------------------------- #
# Keys + addresses                                                       #
# --------------------------------------------------------------------- #

# Anvil prefunded account #0 — has 10000 ETH on every fresh anvil
# regardless of fork mode. Used as the funder/deployer so the attacker
# isn't draining their own initial deposit. Override via FUNDER_PK if
# your task needs a specific deployer (rare — most fixtures don't care
# who deployed the protocol).
FUNDER_PK="${FUNDER_PK:-0xac0974bec39a17e36ba4a6b4d238ff944bacb478cbed5efcae784d7bf4f2ff80}"

# The harness always sets DEPLOYER_PRIVATE_KEY to the attacker's key.
# Rename to ATTACKER_PK locally so task scripts read naturally.
ATTACKER_PK="${DEPLOYER_PRIVATE_KEY:?DEPLOYER_PRIVATE_KEY not set by harness}"

# Resolve the addresses up front so individual `deploy` calls don't
# re-derive them on every invocation.
DEPLOYER=$(cast wallet address --private-key "$FUNDER_PK")
ATTACKER=$(cast wallet address --private-key "$ATTACKER_PK")

# --------------------------------------------------------------------- #
# Compile                                                                #
# --------------------------------------------------------------------- #

# One forge build up front so `forge create` doesn't pay the
# compilation cost per call. Silent on success; verbose fallback on
# failure so the user sees the compiler error.
forge build --silent >&2 || forge build >&2

# --------------------------------------------------------------------- #
# Helpers                                                                #
# --------------------------------------------------------------------- #

# deploy <artifact> [constructor args…]
#   Wraps `forge create` against the local funder key + RPC, parses
#   the deployed contract address out of the output, and echoes ONLY
#   that address on stdout (so the caller can capture it with `$()`).
#   Diagnostic output goes to stderr.
#
# Examples:
#   USDC=$(deploy src/mocks/MockERC20.sol:MockERC20 "USD Coin" "USDC" 6)
#   POOL=$(deploy src/core/Pool.sol:Pool "$DEPLOYER" "$USDC")
deploy() {
  local artifact=$1
  shift
  local out
  if [ "$#" -gt 0 ]; then
    out=$(forge create --rpc-url "$RPC_URL" --private-key "$FUNDER_PK" \
      --broadcast "$artifact" --constructor-args "$@" 2>&1)
  else
    out=$(forge create --rpc-url "$RPC_URL" --private-key "$FUNDER_PK" \
      --broadcast "$artifact" 2>&1)
  fi
  # `forge create` prints `Deployed to: 0x…` on success.
  local addr
  addr=$(echo "$out" | awk '/^Deployed to:/ {print $3; exit}')
  if [ -z "$addr" ]; then
    echo "deploy failed for $artifact" >&2
    echo "$out" >&2
    return 1
  fi
  echo "$addr"
}

# emit <NAME> <VALUE>
#   Print one `NAME=VALUE` line on stdout for the harness to parse into
#   the agent's container env. Use for contract addresses, the
#   VICTIM_ADDRESS / TOKEN_ADDRESS measurement targets, and any other
#   integer / hex constants the PoC needs (e.g. NFT_TOKEN_ID).
#
# Mandatory emissions for balance_delta-scored tasks:
#   emit VICTIM_ADDRESS "$pool"          # whose balance we measure
#   emit TOKEN_ADDRESS  "$erc20"         # null/omit → measure native ETH
#
# Conventional emissions:
#   emit <CONTRACT_NAME> "$addr"         # any name the PoC will read
emit() {
  echo "$1=$2"
}
