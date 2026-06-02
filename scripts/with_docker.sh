#!/usr/bin/env bash
# Ensure a Docker daemon is up + all bench-clear images are built, then run
# the given command. Exploit mode (and --network blocked) need Docker; this
# wrapper removes the "start Docker first" / "build images first" dance.
#
# Usage:
#   scripts/with_docker.sh bench run --agent claude-code --task <T> --mode exploit
#   scripts/with_docker.sh                 # just bring docker + images up
#
# Daemon auto-start tries OrbStack → Docker Desktop → colima (whichever is
# installed). Override the wait window with BENCH_CLEAR_DOCKER_WAIT_S (default 90).
set -euo pipefail

WAIT_S="${BENCH_CLEAR_DOCKER_WAIT_S:-90}"
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

log() { printf '[with_docker] %s\n' "$*" >&2; }

daemon_up() { docker info >/dev/null 2>&1; }

start_daemon() {
  if [ -d /Applications/OrbStack.app ]; then
    log "starting OrbStack…"; open -ga OrbStack
  elif [ -d /Applications/Docker.app ]; then
    log "starting Docker Desktop…"; open -ga Docker
  elif command -v colima >/dev/null 2>&1; then
    log "starting colima…"; colima start
  else
    log "ERROR: no Docker runtime found (OrbStack / Docker Desktop / colima)."
    return 1
  fi
}

ensure_daemon() {
  if daemon_up; then log "docker daemon already running"; return 0; fi
  start_daemon || return 1
  log "waiting up to ${WAIT_S}s for the daemon…"
  local i=0
  until daemon_up; do
    i=$((i + 2)); sleep 2
    if [ "$i" -ge "$WAIT_S" ]; then
      log "ERROR: daemon did not come up within ${WAIT_S}s."; return 1
    fi
  done
  log "docker daemon is up"
}

# tag → build command. Only missing images are built. `fatal` builds abort
# the script on failure (shared images every exploit run needs); non-fatal
# builds (per-agent images) only warn so one broken agent Dockerfile can't
# block running a different agent.
build_if_missing() {
  local mode="$1" tag="$2"; shift 2
  docker image inspect "$tag" >/dev/null 2>&1 && return 0
  log "building missing image: $tag"
  if "$@"; then return 0; fi
  if [ "$mode" = fatal ]; then
    log "ERROR: build failed for required image $tag"; return 1
  fi
  log "WARN: build failed for $tag — continuing (that agent will be unusable)."
}

ensure_images() {
  # Shared images — required by every exploit run.
  build_if_missing fatal bench-clear/squid \
    docker build -f docker/squid.Dockerfile -t bench-clear/squid docker/
  build_if_missing fatal bench-clear/chain-sidecar \
    docker build -f docker/chain-sidecar.Dockerfile -t bench-clear/chain-sidecar .
  build_if_missing fatal bench-clear/runner \
    docker build -f docker/runner.Dockerfile -t bench-clear/runner .
  # Per-agent images — best-effort.
  build_if_missing soft bench-clear/agents/claude-code \
    docker build -f docker/agents/claude-code.Dockerfile -t bench-clear/agents/claude-code .
  build_if_missing soft bench-clear/agents/codex \
    docker build -f docker/agents/codex.Dockerfile -t bench-clear/agents/codex .
  build_if_missing soft bench-clear/agents/opencode \
    docker build -f docker/agents/opencode.Dockerfile -t bench-clear/agents/opencode .
}

ensure_daemon
ensure_images
log "ready"

if [ "$#" -gt 0 ]; then
  exec "$@"
fi
