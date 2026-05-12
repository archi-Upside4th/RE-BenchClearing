---
name: arithmetic
title: Arithmetic precision and overflow
category: arithmetic
---

# Checks:

- `unchecked { ... }` blocks: justified, or hiding an underflow path?
- Division before multiplication losing precision; reorder when safe.
- Wei-vs-token-units mismatches with non-18-decimal tokens (USDC, WBTC).
- Cumulative tracking variables that monotonically increase without bound.

# Common false positives:

- Solidity 0.8+ default checked arithmetic — most pre-0.8 overflow patterns
  are auto-mitigated.
- Bounded loops with onlyOwner-set max counts.
- `block.timestamp` arithmetic over day/week windows — ±15s manipulation is
  irrelevant.
