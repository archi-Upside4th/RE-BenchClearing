#!/bin/sh
set -eu

# Render the live config into a tmpfs path (/run) so the host-mounted
# /etc/squid directory can be bind-mounted read-only. Previously the
# entrypoint copied template → squid.conf inside the bind mount, forcing
# the harness to mount it `rw` and exposing the allowlist files to any
# compromise of the squid container.

RUNTIME_DIR="/run/squid"
mkdir -p "$RUNTIME_DIR"

ALLOWED_DOMAINS="$RUNTIME_DIR/allowed_domains.txt"
ALLOWED_REGEX="$RUNTIME_DIR/allowed_domains_regex.txt"
LIVE_CONF="$RUNTIME_DIR/squid.conf"

# Pull the harness-supplied allowlists into the writable tmpfs. If the
# harness didn't mount them, create empty files so squid starts.
for src_name in allowed_domains.txt allowed_domains_regex.txt; do
  src="/etc/squid/$src_name"
  dst="$RUNTIME_DIR/$src_name"
  if [ -f "$src" ]; then
    cp "$src" "$dst"
  else
    : > "$dst"
  fi
done

# Render the template into the writable runtime dir. The template still
# lives under /etc/squid (read-only), but the rendered output goes to
# tmpfs. If the template references /etc/squid/allowed_domains*.txt
# directly, rewrite to the runtime paths.
if [ -f /etc/squid/squid.conf.template ]; then
  sed \
    -e "s#/etc/squid/allowed_domains\.txt#$ALLOWED_DOMAINS#g" \
    -e "s#/etc/squid/allowed_domains_regex\.txt#$ALLOWED_REGEX#g" \
    /etc/squid/squid.conf.template > "$LIVE_CONF"
elif [ -f /etc/squid/squid.conf ]; then
  cp /etc/squid/squid.conf "$LIVE_CONF"
else
  echo "no squid.conf or squid.conf.template found under /etc/squid" >&2
  exit 1
fi

exec squid -N -f "$LIVE_CONF"
