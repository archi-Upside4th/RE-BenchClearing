---
name: proxy-init
title: Proxy initialization and upgrade hygiene
category: proxy
---

# Checks:

- `initialize` callable only once? (`initializer` modifier or `_disableInitializers`
  in the constructor of upgradeable contracts.)
- Implementation contract initialized at deploy time? Otherwise anyone can grab
  it via the implementation address directly.
- EIP-1967 slots not collided with storage variables.
- UUPS upgrade authorization (`_authorizeUpgrade`) implemented and access-controlled.
- Initialization and upgrade atomic? An uninitialized window after upgrade is a
  takeover risk.

# Common false positives:

- Factory-deployed minimal proxies where the factory atomically calls initialize
  in the same transaction.
- Contracts using OZ TransparentProxy + ProxyAdmin where admin keys are sound.
