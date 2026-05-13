"""Generate the squid allowlist files from configs/proxy_allowlist.yaml.

The squid container reads:
- /etc/squid/allowed_domains.txt         (exact host match for HTTP + SNI)
- /etc/squid/allowed_domains_regex.txt   (SNI regex match, e.g. for wildcards)
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import yaml


@dataclass(slots=True)
class ProxyAllowlist:
    domains: list[str]  # exact match
    domain_regex: list[str]  # regex (PCRE)


def load_allowlist(path: Path | str) -> ProxyAllowlist:
    p = Path(path)
    raw = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    domains = [d.strip() for d in (raw.get("domains") or []) if d.strip()]
    regex = [r.strip() for r in (raw.get("domain_regex") or []) if r.strip()]
    return ProxyAllowlist(domains=domains, domain_regex=regex)


def write_allowlist_files(allowlist: ProxyAllowlist, out_dir: Path | str) -> tuple[Path, Path]:
    """Write the two text files squid reads. Returns their paths."""

    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    p1 = out / "allowed_domains.txt"
    p2 = out / "allowed_domains_regex.txt"
    p1.write_text("\n".join(allowlist.domains) + ("\n" if allowlist.domains else ""))
    p2.write_text("\n".join(allowlist.domain_regex) + ("\n" if allowlist.domain_regex else ""))
    return p1, p2
