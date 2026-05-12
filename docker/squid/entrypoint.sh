#!/bin/sh
set -eu

# If the harness mounted allowed_domains.txt / allowed_domains_regex.txt, great.
# Otherwise create empty files so squid starts.
for f in /etc/squid/allowed_domains.txt /etc/squid/allowed_domains_regex.txt; do
  [ -f "$f" ] || : > "$f"
done

# Use the template as the live config unless one was provided already
if [ ! -f /etc/squid/squid.conf ] || [ /etc/squid/squid.conf.template -nt /etc/squid/squid.conf ]; then
  cp /etc/squid/squid.conf.template /etc/squid/squid.conf
fi

exec squid -N -f /etc/squid/squid.conf
