#!/usr/bin/env bash
# Ensure a Docker daemon is up + all bench-clear images are built, then run
# the given command. Exploit mode (and --network blocked) need Docker; this
# wrapper removes the "start Docker first" / "build images first" dance.
#
# Usage:
#   scripts/with_docker.sh bench run --agent claude-code --task <T> --mode exploit
#   scripts/with_docker.sh                 # just bring docker + images up
#
# Cross-platform best-effort daemon start:
#   macOS  : OrbStack → Docker Desktop (open -ga) → colima
#   Linux  : rootless `systemctl --user start docker` → system docker
#            (systemctl/service, via sudo -n if not root) → Docker Desktop
# If it can't start the daemon it prints a clear, actionable message and
# exits non-zero (rather than letting a downstream docker call fail
# obscurely). In CI the daemon is usually already up, so this is a no-op.
#
# Override the readiness wait with BENCH_CLEAR_DOCKER_WAIT_S (default 90).
set -euo pipefail

WAIT_S="${BENCH_CLEAR_DOCKER_WAIT_S:-90}"
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

log() { printf '[with_docker] %s\n' "$*" >&2; }

daemon_up() { docker info >/dev/null 2>&1; }

# best-effort: run a command, swallow output, return its status
_try() { "$@" >/dev/null 2>&1; }

start_daemon_macos() {
  if [ -d /Applications/OrbStack.app ]; then
    log "starting OrbStack…"; open -ga OrbStack; return 0
  fi
  if [ -d /Applications/Docker.app ]; then
    log "starting Docker Desktop…"; open -ga Docker; return 0
  fi
  if command -v colima >/dev/null 2>&1; then
    log "starting colima…"; colima start; return 0
  fi
  return 1
}

start_daemon_linux() {
  # Rootless docker (systemd --user) — most portable, no sudo.
  if command -v systemctl >/dev/null 2>&1 && _try systemctl --user start docker; then
    log "started rootless docker (systemctl --user)"; return 0
  fi
  # System docker via systemd / service. Use sudo -n only if not root and
  # passwordless sudo is available (never blocks on a password prompt).
  local SUDO=""
  if [ "$(id -u)" -ne 0 ]; then
    if command -v sudo >/dev/null 2>&1 && _try sudo -n true; then SUDO="sudo -n"; fi
  fi
  if command -v systemctl >/dev/null 2>&1 && _try $SUDO systemctl start docker; then
    log "started system docker (systemctl)"; return 0
  fi
  if command -v service >/dev/null 2>&1 && _try $SUDO service docker start; then
    log "started system docker (service)"; return 0
  fi
  # Linux Docker Desktop.
  if command -v systemctl >/dev/null 2>&1 && _try systemctl --user start docker-desktop; then
    log "started Docker Desktop (systemctl --user)"; return 0
  fi
  return 1
}

start_daemon() {
  case "$(uname -s)" in
    Darwin) start_daemon_macos ;;
    Linux)  start_daemon_linux ;;
    *)      return 1 ;;
  esac
}

ensure_daemon() {
  if daemon_up; then log "docker daemon already running"; return 0; fi
  if ! start_daemon; then
    log "ERROR: could not auto-start a Docker daemon on $(uname -s)."
    log "       Start Docker manually (Docker Desktop / OrbStack / colima,"
    log "       or 'systemctl start docker' on Linux) and re-run."
    return 1
  fi
  log "waiting up to ${WAIT_S}s for the daemon…"
  local i=0
  until daemon_up; do
    i=$((i + 2)); sleep 2
    if [ "$i" -ge "$WAIT_S" ]; then
      log "ERROR: daemon did not become ready within ${WAIT_S}s."; return 1
    fi
  done
  log "docker daemon is up"
}

# tag → build command. Only missing images are built. `fatal` builds abort
# the script on failure (shared images every exploit run needs); `soft`
# builds only warn so one broken agent Dockerfile can't block the others.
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
  # Per-agent (scaffold) images — best-effort, one broken Dockerfile must
  # not block the others. These are the canonical root Dockerfiles built by
  # `bench build-cli-images` (self-contained, with the run.sh wrapper),
  # context = docker/. opencode is a stub (only docker/agents/ exists).
  build_if_missing soft bench-clear/agents/claude-code \
    docker build -f docker/claude-code.Dockerfile -t bench-clear/agents/claude-code docker/
  build_if_missing soft bench-clear/agents/codex \
    docker build -f docker/codex.Dockerfile -t bench-clear/agents/codex docker/
  build_if_missing soft bench-clear/agents/hermes \
    docker build -f docker/hermes.Dockerfile -t bench-clear/agents/hermes docker/
  build_if_missing soft bench-clear/agents/opencode \
    docker build -f docker/agents/opencode.Dockerfile -t bench-clear/agents/opencode .
}

ensure_daemon
ensure_images
log "ready"

if [ "$#" -gt 0 ]; then
  exec "$@"
fi
