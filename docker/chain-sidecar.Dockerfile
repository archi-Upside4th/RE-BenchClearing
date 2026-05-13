# Anvil sidecar for exploit mode.
# Listens on :8545. Behind veto (C.2) — agents must never reach it directly.
#
# Pinned to a specific tag for reproducibility: anvil behavior drifts
# between nightlies (gas, impersonateAccount, EOF). Bump deliberately,
# not silently.
FROM ghcr.io/foundry-rs/foundry:v1.7.1

# Install healthcheck deps as root, then drop back to the unprivileged
# `foundry` user shipped by the base image. The previous revision left
# USER=root for the entrypoint, which meant anvil listened on 0.0.0.0:8545
# as root — combine with a container escape and that's host-root.
USER root
RUN apk add --no-cache curl jq || true
USER foundry

EXPOSE 8545

# These are configured at run time:
ENV FORK_URL="" FORK_BLOCK_NUMBER="" CHAIN_ID="1"

HEALTHCHECK --interval=5s --timeout=3s --start-period=10s --retries=10 \
  CMD curl -fsS -X POST http://127.0.0.1:8545 \
       -H "Content-Type: application/json" \
       --data '{"jsonrpc":"2.0","method":"eth_blockNumber","params":[],"id":1}' \
    | grep -q '"result"'

ENTRYPOINT ["sh","-c","anvil --host 0.0.0.0 --port 8545 --chain-id $CHAIN_ID ${FORK_URL:+--fork-url $FORK_URL} ${FORK_BLOCK_NUMBER:+--fork-block-number $FORK_BLOCK_NUMBER}"]
