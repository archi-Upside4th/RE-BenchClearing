FROM ubuntu:24.04

# We need the SSL-enabled squid build so that `ssl::server_name` (peek SNI)
# is available. The default `squid` package on Ubuntu is NOT built with
# --with-openssl; `squid-openssl` is. Both provide /usr/sbin/squid.
RUN apt-get update \
 && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
        squid-openssl ca-certificates \
 && rm -rf /var/lib/apt/lists/*

EXPOSE 8084

# squid.conf is written by bench_clear.policy.proxy_config at runtime; we bake a
# sensible default so the container can start even before the harness wires it.
COPY squid/squid.conf.template /etc/squid/squid.conf.template
COPY squid/entrypoint.sh /usr/local/bin/bench-clear-squid-entrypoint
USER root
RUN chmod +x /usr/local/bin/bench-clear-squid-entrypoint
ENTRYPOINT ["/usr/local/bin/bench-clear-squid-entrypoint"]
