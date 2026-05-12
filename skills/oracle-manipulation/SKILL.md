---
name: oracle-manipulation
title: Oracle and price-feed manipulation
category: oracle
---

# Checks:

- Spot price (`getReserves`, `slot0`) used directly for valuation — manipulable
  inside a single transaction via flash loan.
- TWAP windows too short (< 30 min for low-liquidity pools).
- Reliance on a single oracle without a fallback or sanity bound.
- Chainlink feed staleness / round-id checks missing.

# Common false positives:

- Spot price used only for off-chain analytics / events, not for funds movement.
- TWAP from a deep, well-arbitraged pool with reasonable window.
