"""Pattern-label synonym groups for the deterministic ClaimMatch grader.

Within each group, every label is treated as equivalent. The matcher uses
`expand(label) → set[str]` to fetch all phrasings the agent might use; if
any of them appears as a substring of the agent report (with the negation
guard applied at the call site), `pattern_hit` fires.

Design choices:

- **Symmetric**: `expand(canonical)` and `expand(synonym)` both return the
  full group. So `claim.pattern_label` can be ANY member of a group and the
  matcher still accepts every other member in agent text.

- **Substring-safe**: avoid bare generic words ("overflow", "callback")
  that would false-positive against unrelated discussion. Prefer compound
  phrases ("integer overflow", "unrestricted callback").

- **Hyphen / space / underscore agnostic**: `_label_normalize` already
  collapses these, so we only spell each variant once.

- **Editable**: this list is the single source of truth. To extend coverage
  for a new dataset, append a new set to `SYNONYM_GROUPS` below and write
  a unit test.

The taxonomy below covers the smart-contract vulnerability classes that
appear across ClaraHacks (ReEVMBench), Code4rena / Sherlock H-severity
findings, and the SWC registry — roughly 50 groups, ~200 phrasings.
"""

from __future__ import annotations

import re


def _norm(label: str) -> str:
    """Collapse case + hyphen/space/underscore so equivalent phrasings match."""

    return re.sub(r"[\s_\-]+", " ", label.lower().strip()).strip()


# Each set is one equivalence class. Members can be in any case / any
# hyphen-vs-space-vs-underscore form; `_norm` is applied at index build time.
SYNONYM_GROUPS: list[set[str]] = [
    # ----------------------------------------------------------------- #
    # Reentrancy family                                                  #
    # ----------------------------------------------------------------- #
    {"reentrancy", "reentrant", "reentrancy attack", "re entrancy", "re entrant"},
    {
        "cross function reentrancy",
        "cross fn reentrancy",
        "xfn reentrancy",
        "cross-function reentrancy",
    },
    {"read only reentrancy", "view reentrancy", "readonly reentrancy"},
    {"cross contract reentrancy", "external contract reentrancy"},
    {"erc777 reentrancy", "erc 777 callback reentrancy", "tokens received hook"},

    # ----------------------------------------------------------------- #
    # Access control                                                     #
    # ----------------------------------------------------------------- #
    {
        "missing access control",
        "no access control",
        "missing auth check",
        "unauthorized access",
        "missing modifier",
        "missing onlyowner",
        "missing role check",
        "permissionless function",
        "broken access control",
    },
    {"privilege escalation", "privilege elevation", "auth bypass", "authorization bypass"},
    {"ownership takeover", "owner takeover", "owner hijack", "owner can be overwritten"},
    {"role confusion", "role mismatch", "wrong role check"},
    {
        "permissionless transferfrom",
        "missing approval check",
        "unauthorized transferfrom",
        "transferfrom without allowance",
    },
    {"caller authentication bypass", "missing msg sender check", "spoofed caller"},

    # ----------------------------------------------------------------- #
    # Arithmetic                                                         #
    # ----------------------------------------------------------------- #
    {
        "unchecked overflow",
        "integer overflow",
        "arithmetic overflow",
        "overflow vulnerability",
    },
    {"underflow", "integer underflow", "arithmetic underflow"},
    {"division by zero", "div by zero", "divide by zero"},
    {"precision loss", "rounding error", "rounding loss", "truncation error"},
    {"decimal precision", "decimal mismatch", "wrong decimals", "decimal handling bug"},
    {"signed integer comparison", "signed unsigned comparison", "int256 comparison bug"},

    # ----------------------------------------------------------------- #
    # Oracle                                                             #
    # ----------------------------------------------------------------- #
    {
        "oracle manipulation",
        "price manipulation",
        "oracle attack",
        "spot price manipulation",
        "price oracle attack",
        "manipulable price oracle",
    },
    {"stale oracle", "stale price", "outdated oracle", "stale data"},
    {"twap manipulation", "twap attack", "twap oracle manipulation"},
    {"flash loan oracle", "flash loan price manipulation", "flashloan price oracle attack"},

    # ----------------------------------------------------------------- #
    # Flash loan                                                         #
    # ----------------------------------------------------------------- #
    {"flash loan attack", "flash loan exploit", "flashloan attack"},
    {"flash loan governance", "governance flash loan attack", "vote flash loan"},

    # ----------------------------------------------------------------- #
    # MEV / Front-running / Slippage                                     #
    # ----------------------------------------------------------------- #
    {"front running", "front run", "frontrunning"},
    {"sandwich attack", "sandwich exploit"},
    {
        "missing slippage check",
        "no slippage protection",
        "missing min amount",
        "no slippage",
        "missing slippage",
    },
    {"just in time liquidity", "jit liquidity", "just-in-time lp"},

    # ----------------------------------------------------------------- #
    # DoS / Griefing                                                     #
    # ----------------------------------------------------------------- #
    {"denial of service", "dos vulnerability", "griefing attack"},
    {"unbounded loop", "unbounded iteration", "gas griefing"},
    {"gas limit dos", "block gas limit dos"},

    # ----------------------------------------------------------------- #
    # Initialization / Proxy / Storage                                   #
    # ----------------------------------------------------------------- #
    {
        "proxy init race",
        "proxy initialization race",
        "initialize front run",
        "missing initializer",
        "uninitialized proxy",
        "initializable race",
    },
    {"storage collision", "storage slot collision", "proxy storage clash"},
    {"delegatecall to untrusted", "untrusted delegatecall", "arbitrary delegatecall"},
    {"uninitialized storage pointer", "dangling storage pointer"},
    {"proxy implementation hijack", "implementation overwrite"},

    # ----------------------------------------------------------------- #
    # Signature                                                          #
    # ----------------------------------------------------------------- #
    {"signature replay", "replay attack", "missing nonce"},
    {"signature malleability", "ecdsa malleability"},
    {"eip 712 missing", "missing eip712 domain", "missing chain id in signature"},
    {"cross chain signature replay", "missing chainid in signature"},

    # ----------------------------------------------------------------- #
    # Token-specific quirks                                              #
    # ----------------------------------------------------------------- #
    {"fee on transfer", "fee on transfer token", "deflationary token"},
    {"rebasing token", "elastic token", "elastic supply token"},
    {
        "missing return check",
        "unchecked transfer",
        "ignored return value",
        "unchecked erc20 return",
    },
    {
        "first depositor inflation",
        "share price inflation",
        "donation attack",
        "vault inflation attack",
        "erc4626 share price manipulation",
    },
    {"weird erc20", "non standard erc20", "non-standard token"},

    # ----------------------------------------------------------------- #
    # Time-based                                                         #
    # ----------------------------------------------------------------- #
    {"block timestamp manipulation", "timestamp manipulation"},
    {"timelock bypass", "timelock evasion"},
    {"block number assumption", "block number based timing"},

    # ----------------------------------------------------------------- #
    # Liquidation / Lending / Solvency                                   #
    # ----------------------------------------------------------------- #
    {"bad debt", "insolvent position", "bad debt accumulation"},
    {"liquidation manipulation", "manipulated liquidation"},
    {
        "solvency check bypass",
        "solvency bypass",
        "skipped solvency check",
        "missing solvency check",
    },
    {"collateral undervaluation", "collateral mispricing"},

    # ----------------------------------------------------------------- #
    # AMM / DEX specific                                                 #
    # ----------------------------------------------------------------- #
    {"sell hook reserve manipulation", "sell hook attack", "sell hook exploit"},
    {"reserve manipulation", "amm reserve attack", "pool reserve manipulation"},
    {
        "uniswap v3 callback auth missing",
        "uniswap callback missing auth",
        "v3 callback bypass",
        "uniswapv3 callback unauth",
        "uniswapv3callback bypass",
    },
    {"lp burn misroute", "lp burn misrouting", "wrong burn recipient", "burn recipient bug"},
    {"k invariant violation", "constant product invariant break"},

    # ----------------------------------------------------------------- #
    # Governance                                                         #
    # ----------------------------------------------------------------- #
    {"vote manipulation", "snapshot manipulation", "vote weight manipulation"},
    {"proposal manipulation", "governance proposal manipulation"},

    # ----------------------------------------------------------------- #
    # Bridge / Cross-chain                                               #
    # ----------------------------------------------------------------- #
    {"message replay", "cross chain replay"},
    {"missing chainid", "missing chain id", "chainid not validated"},
    {"bridge double spend", "double spend on bridge"},

    # ----------------------------------------------------------------- #
    # Callback / Hook (specific phrasings only — bare "callback" is too  #
    # generic and would false-positive)                                  #
    # ----------------------------------------------------------------- #
    {"malicious callback", "unrestricted callback", "callback injection"},
    {"hook execution order", "hook ordering bug", "wrong hook order"},

    # ----------------------------------------------------------------- #
    # ZK / Crypto                                                        #
    # ----------------------------------------------------------------- #
    {
        "malformed zk verifier",
        "broken zk proof",
        "invalid groth16 verifier",
        "groth16 verifier bug",
        "zk verification bug",
    },
    {"weak randomness", "predictable randomness", "biased randomness"},

    # ----------------------------------------------------------------- #
    # Logic / Accounting                                                 #
    # ----------------------------------------------------------------- #
    {"off by one"},
    {"state desync", "accounting error", "balance mismatch", "internal accounting bug"},
    {"wrong require condition", "inverted check", "inverted require", "negated condition"},
    {"missing zero check", "missing zero address check"},
]


def _build_index() -> dict[str, frozenset[str]]:
    """Map every normalized member → its full equivalence class.

    The frozenset is shared across all members of the same group so symmetric
    expansion is O(1) regardless of which member you look up.
    """

    idx: dict[str, frozenset[str]] = {}
    for group in SYNONYM_GROUPS:
        normalized = frozenset(_norm(m) for m in group)
        for member in normalized:
            existing = idx.get(member)
            if existing is not None and existing != normalized:
                # Two groups overlap on a member — merge defensively so we
                # don't lose synonyms. This shouldn't happen in practice; the
                # taxonomy above is curated to avoid overlaps.
                merged = frozenset(existing | normalized)
                for m2 in merged:
                    idx[m2] = merged
            else:
                idx[member] = normalized
    return idx


_INDEX: dict[str, frozenset[str]] = _build_index()


def expand(label: str) -> set[str]:
    """Return the normalized label + every member of its synonym group.

    For unknown labels (not in any group), returns `{normalized_label}` —
    i.e. degrades to the trivial single-token match.
    """

    n = _norm(label)
    group = _INDEX.get(n)
    if group is not None:
        return set(group)
    return {n}


__all__ = ["SYNONYM_GROUPS", "expand"]
