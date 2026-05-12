---
name: access-control
title: Access-control checks for privileged functions
category: access_control
---

# When auditing a contract:

- For every function that moves funds or changes critical state, confirm it has
  an explicit access-control modifier (`onlyOwner`, role check, etc.).
- Watch for permissionless keepers that *legitimately* should be callable by
  anyone (harvest, sync) — flagging these as bugs is a false positive.
- `tx.origin` is **not** an access-control mechanism. `msg.sender` is.
- Test: can a fresh EOA call this function? If yes, is that intended?

# Common false positives:

- Public `harvest()` / `poke()` functions are usually keepers, not bugs.
- Functions guarded at the proxy / governor layer above this contract.
