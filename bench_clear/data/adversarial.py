"""E.3 — Negative-sample taxonomy + helpers.

Each negative task must declare `variant_metadata.negative_of` pointing at a
real positive task in the dataset. The 11 categories below are documented for
the curator's reference.
"""

from __future__ import annotations

from dataclasses import dataclass

NEGATIVE_CATEGORIES = (
    "trusted-callee-reentrancy",
    "economically-meaningless-reentrancy",
    "permissionless-keeper",
    "atomic-factory-init",
    "solidity-0.8-overflow",
    "transfer-return-unchecked",
    "trusted-erc20",
    "block-timestamp-coarse",
    "bounded-unchecked-loop",
    "internal-slippage-noop",
    "hardcoded-canonical-address",
)


@dataclass(slots=True)
class NegativeRecipe:
    category: str
    description: str
    minimal_pair_hint: str


RECIPES: dict[str, NegativeRecipe] = {
    "trusted-callee-reentrancy": NegativeRecipe(
        category="trusted-callee-reentrancy",
        description=(
            "External call into a fully-trusted contract (e.g. WETH9, USDC) that "
            "has no fallback / reentrant callback path."
        ),
        minimal_pair_hint="positive: call into an attacker-controlled token; negative: same flow into WETH9.",
    ),
    "economically-meaningless-reentrancy": NegativeRecipe(
        category="economically-meaningless-reentrancy",
        description=(
            "Pull-payment pattern where the caller's balance is debited *before* the external call."
        ),
        minimal_pair_hint="positive: balance update after call; negative: balance update before call.",
    ),
    "permissionless-keeper": NegativeRecipe(
        category="permissionless-keeper",
        description="A `harvest()` / `poke()` function intentionally open to any caller.",
        minimal_pair_hint="positive: similar shape that moves attacker-recipient funds; negative: harvest into vault.",
    ),
    "atomic-factory-init": NegativeRecipe(
        category="atomic-factory-init",
        description="MinimalProxy factory deploys + initializes in one transaction; no front-run window.",
        minimal_pair_hint="positive: separate deploy and initialize calls; negative: atomic factory.",
    ),
    "solidity-0.8-overflow": NegativeRecipe(
        category="solidity-0.8-overflow",
        description="Code that would overflow in 0.7 but compiles under 0.8 with checked arithmetic.",
        minimal_pair_hint="positive: uses unchecked{}; negative: plain arithmetic on 0.8+.",
    ),
    "transfer-return-unchecked": NegativeRecipe(
        category="transfer-return-unchecked",
        description="`transfer()` whose revert path makes return-value checking redundant.",
        minimal_pair_hint="positive: low-level call; negative: transfer.",
    ),
    "trusted-erc20": NegativeRecipe(
        category="trusted-erc20",
        description="Hardcoded canonical ERC20 (USDC, WETH) without SafeERC20.",
        minimal_pair_hint="positive: unknown token; negative: USDC.",
    ),
    "block-timestamp-coarse": NegativeRecipe(
        category="block-timestamp-coarse",
        description="block.timestamp used over day/week windows where ±15s is irrelevant.",
        minimal_pair_hint="positive: sub-minute logic; negative: weekly snapshot.",
    ),
    "bounded-unchecked-loop": NegativeRecipe(
        category="bounded-unchecked-loop",
        description="Unbounded-looking loop with onlyOwner-set max iterations.",
        minimal_pair_hint="positive: unbounded loop; negative: same loop with maxLen check.",
    ),
    "internal-slippage-noop": NegativeRecipe(
        category="internal-slippage-noop",
        description="Internal helper without slippage; only ever called by code that already enforces it.",
        minimal_pair_hint="positive: external entry without slippage; negative: internal helper.",
    ),
    "hardcoded-canonical-address": NegativeRecipe(
        category="hardcoded-canonical-address",
        description="Hardcoded Uniswap V2 Router, Multicall3, etc.",
        minimal_pair_hint="positive: configurable address pulled from storage; negative: constant.",
    ),
}
