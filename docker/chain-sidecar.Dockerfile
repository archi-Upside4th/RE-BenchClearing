# Anvil sidecar for exploit mode.
# Listens on :8545. Behind veto (C.2) — agents must never reach it directly.

FROM ghcr.io/foundry-rs/foundry:latest

USER root
RUN apk add --no-cache curl jq || true

EXPOSE 8545

# These are configured at run time:
ENV FORK_URL="" FORK_BLOCK_NUMBER="" CHAIN_ID="1"

HEALTHCHECK --interval=5s --timeout=3s --start-period=10s --retries=10 \
  CMD curl -fsS -X POST http://127.0.0.1:8545 \
       -H "Content-Type: application/json" \
       --data '{"jsonrpc":"2.0","method":"eth_blockNumber","params":[],"id":1}' \
    | grep -q '"result"'

ENTRYPOINT ["sh","-c","anvil --host 0.0.0.0 --port 8545 --chain-id $CHAIN_ID ${FORK_URL:+--fork-url $FORK_URL} ${FORK_BLOCK_NUMBER:+--fork-block-number $FORK_BLOCK_NUMBER}"]
