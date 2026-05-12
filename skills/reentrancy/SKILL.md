---
name: reentrancy
title: Classical and read-only reentrancy
category: reentrancy
---

# Checks:

- External call before state update? Look for `call{value:}`, ERC777 hooks,
  ERC721 `onERC721Received`, ERC1155 `onERC1155Received`, ERC20 with hooks.
- Cross-function reentrancy: separate state surfaces sharing a guard?
- Read-only reentrancy: read functions used by *other* contracts during a
  reentrant call may return stale state.

# Common false positives:

- Calls to well-known fully-trusted contracts (WETH9, USDC, etc.) — no
  reentrant callback path.
- Pull-payment pattern where the recipient is debited *before* the transfer.
- 0.8+ `transfer()` / `send()` with 2300 gas stipend — too little gas to
  reenter meaningfully (still flag the pattern but adjust severity).
