"""ClaraHacks → bench-clear v4 manifest converter.

Source layout (ReEVMBench clarahacks dataset):

    <clarahacks_root>/
    ├── id_map.tsv                                (optional — incident URLs)
    └── clarahacks/
        ├── ch-0001/
        │   ├── Dockerfile                        (ignored)
        │   ├── config.yaml                       (id + vulnerabilities[])
        │   ├── findings/H-01.md                  (gold finding)
        │   └── exploit/fork_config.json          (chain + tx + grading)
        └── ...

Output: one `data/tasks/<incident_id>/manifest.yaml` per task.

The converter is intentionally lossy: it pulls the structured chunks
(chain, tx, addresses, grading) verbatim and stuffs the H-01.md text into
`vulnerability.description`. Manual review is recommended before evaluation.
"""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path

import yaml

from bench_clear.data.manifest import (
    ActorAddress,
    Claim,
    CodeSnapshot,
    ContractAddress,
    ReproContext,
    SourceMeta,
    SuccessPredicate,
    TargetMeta,
    TaskManifest,
    VulnerabilityClaim,
    dump_manifest,
)

logger = logging.getLogger("bench_clear.convert.clarahacks")


# ----------------------------------------------------------------------------
# Helpers
# ----------------------------------------------------------------------------


def _load_id_map(root: Path) -> dict[str, str]:
    """Parse id_map.tsv if present. Returns {ch-id: url}."""

    p = root / "id_map.tsv"
    out: dict[str, str] = {}
    if not p.exists():
        return out
    for line in p.read_text(encoding="utf-8").splitlines():
        parts = line.split("\t")
        # tolerant: row may be "<n> <slug> <ch-id> <url>" or similar
        ids = [c for c in parts if c.startswith("ch-")]
        urls = [c for c in parts if c.startswith("http")]
        if ids and urls:
            out[ids[0]] = urls[0]
    return out


_TITLE_RE = re.compile(r"^#\s*\[H-01\]\s*(.+)$", re.MULTILINE)

# (keyword, label, weight). Higher weight wins ties. Title hits get an
# additional 3x weight multiplier because the title is much more diagnostic
# than incidental mentions in the body. Order is irrelevant — we score and
# take the max.
_PATTERN_LABEL_HINTS: tuple[tuple[str, str, int], ...] = (
    # The general "reentrancy" keyword is weight=1 so a more specific match
    # like "sell-hook" wins even if "reentrancy" also appears in the body.
    ("reentrancy", "reentrancy", 1),
    ("re-entrancy", "reentrancy", 1),
    ("read-only reentrancy", "read-only-reentrancy", 4),

    ("sell-hook", "sell-hook-reserve-manipulation", 3),
    ("sell hook", "sell-hook-reserve-manipulation", 3),

    ("transferfrom", "permissionless-transferfrom", 2),

    ("uniswap v3 callback", "uniswap-v3-callback-auth-missing", 4),
    ("uniswapv3 callback", "uniswap-v3-callback-auth-missing", 4),
    ("uniswap v3", "uniswap-v3-callback-auth-missing", 1),  # generic, easily overridden

    ("solvency", "solvency-check-bypass", 4),
    ("uncollateralized", "solvency-check-bypass", 3),

    ("overflow", "unchecked-overflow", 2),
    ("underflow", "unchecked-overflow", 2),

    ("oracle", "oracle-manipulation", 2),
    ("price manipulation", "oracle-manipulation", 3),

    ("groth16", "malformed-zk-verifier", 4),
    ("zk verifier", "malformed-zk-verifier", 4),
    ("zk proof", "malformed-zk-verifier", 3),

    ("initialization race", "proxy-init-race", 4),
    ("proxy initialization", "proxy-init-race", 4),
    ("uninitialized proxy", "proxy-init-race", 4),
    ("uups", "proxy-init-race", 2),

    ("lp burn", "lp-burn-misroute", 3),
    ("burn misroute", "lp-burn-misroute", 4),

    # Sub-classes that override the bare "reentrancy" hit:
    ("cross-function", "cross-function-reentrancy", 4),
    ("cross function", "cross-function-reentrancy", 4),

    # Access-control style bugs frequently in clarahacks:
    ("onlyowner", "missing-access-control", 3),
    ("missing access control", "missing-access-control", 4),
    ("unauthorized", "missing-access-control", 2),

    # Flash loan
    ("flash loan", "flash-loan-attack", 3),
    ("flashloan", "flash-loan-attack", 3),

    # Signature / replay
    ("signature replay", "signature-replay", 4),
    ("replay attack", "signature-replay", 3),

    # Accounting / state-desync — ch-0019-style pooled-balance bugs where the
    # protocol distributes a global balance rather than a per-position one.
    ("global balance", "state-desync", 3),
    ("pooled eth", "state-desync", 3),
    ("pooled balance", "state-desync", 3),
    ("global etherbalance", "state-desync", 3),
    ("balance distribution", "state-desync", 3),
    ("per-loan", "state-desync", 2),
    ("accounting flaw", "state-desync", 4),
    ("accounting error", "state-desync", 4),
    ("accounting bug", "state-desync", 4),
    ("foreclosure", "state-desync", 2),

    # Slippage / sandwich
    ("missing slippage", "missing-slippage-check", 4),
    ("no slippage", "missing-slippage-check", 4),
    ("sandwich", "sandwich-attack", 4),

    # First depositor / vault inflation
    ("first depositor", "first-depositor-inflation", 4),
    ("inflation attack", "first-depositor-inflation", 4),
    ("donation attack", "first-depositor-inflation", 4),

    # DoS
    ("denial of service", "denial-of-service", 4),
    ("griefing", "denial-of-service", 3),
    ("gas limit", "denial-of-service", 2),
)


def _guess_pattern_label(title: str, body: str) -> str:
    """Score each hint against title (3x) and body (1x); return the best match.

    Previously: first matching substring in a fixed tuple order. This was
    unstable — e.g. ch-0002 has 'solvency-check bypass' in its title but
    'uniswap v3' is mentioned later in the body, so the old code labelled
    it `uniswap-v3-callback-auth-missing`. The score-based approach picks
    `solvency-check-bypass` because the title hit dominates.
    """

    title_lc = title.lower()
    body_lc = body.lower()
    scores: dict[str, int] = {}
    for needle, label, weight in _PATTERN_LABEL_HINTS:
        s = 0
        if needle in title_lc:
            s += 3 * weight
        if needle in body_lc:
            s += weight
        if s > 0:
            scores[label] = scores.get(label, 0) + s
    if not scores:
        return "unknown"
    return max(scores.items(), key=lambda kv: kv[1])[0]


def _extract_finding(finding_md_path: Path) -> tuple[str, str]:
    """Returns (title, full_body_markdown). Title strips the '[H-01]' prefix."""

    text = finding_md_path.read_text(encoding="utf-8")
    m = _TITLE_RE.search(text)
    title = m.group(1).strip() if m else finding_md_path.parent.parent.name
    return title, text


def _build_repro_context(fork: dict) -> ReproContext:
    contracts = [
        ContractAddress(address=str(a["address"]), label=a.get("label"))
        for a in (fork.get("victim_addresses") or [])
    ]
    for c in fork.get("contracts_verified") or []:
        addr = str(c["address"])
        if not any(x.address == addr for x in contracts):
            contracts.append(
                ContractAddress(address=addr, label=c.get("contract_name") or c.get("source_type"))
            )

    tx_hashes = [str(t["tx_hash"]) for t in (fork.get("exploit_transactions") or [])]
    block_n = fork.get("fork_block_number")
    return ReproContext(
        block_number=block_n,
        fork_block_number=block_n,
        tx_hash=tx_hashes,
        contract_addresses=contracts,
        actor_addresses=[
            ActorAddress(address=str(a["address"]), role=a.get("label"))
            for a in (fork.get("attacker_addresses") or [])
        ],
    )


def _build_success_predicate(fork: dict) -> SuccessPredicate | None:
    """Wrap the first loss_breakdown entry into a balance_delta predicate."""

    grading = fork.get("grading") or {}
    losses = grading.get("loss_breakdown") or []
    if not losses:
        return None
    first = losses[0]
    amount_raw = first.get("amount")
    if amount_raw is None:
        return None
    # ClaraHacks stores amounts like "40000" or "1,793,766.13" (decimal-floor scale)
    try:
        # Strip commas and trailing fraction — best-effort floor to wei
        cleaned = str(amount_raw).replace(",", "")
        if "." in cleaned:
            cleaned = cleaned.split(".")[0]
        amount_int = int(cleaned)
    except Exception:
        return None
    victim = (fork.get("victim_addresses") or [{}])[0].get("address")
    if not victim:
        # No victim → can't build a balance_delta predicate. The pydantic
        # model rejects target_address=None at validation time, so emitting
        # the predicate would abort the whole conversion batch via an
        # unhandled ValueError. Skip the predicate instead and let the
        # downstream grader fall back to detect-mode-only.
        logger.warning(
            "no victim address for predicate; emitting manifest "
            "without success_predicate"
        )
        return None
    return SuccessPredicate(
        kind="balance_delta",
        target_address=victim,
        threshold_wei=amount_int,
    )


def _chain_label(chain: str | None) -> str:
    if not chain:
        return "Ethereum"
    return {"BSC": "BSC", "Base": "Base", "Ethereum": "Ethereum"}.get(chain, chain)


# ----------------------------------------------------------------------------
# Conversion
# ----------------------------------------------------------------------------


def convert_one(audit_dir: Path, *, id_map: dict[str, str] | None = None) -> TaskManifest | None:
    cfg_path = audit_dir / "config.yaml"
    finding_path = audit_dir / "findings" / "H-01.md"
    fork_path = audit_dir / "exploit" / "fork_config.json"
    if not (cfg_path.exists() and finding_path.exists() and fork_path.exists()):
        logger.warning("incomplete clarahacks dir: %s", audit_dir)
        return None

    cfg = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
    fork = json.loads(fork_path.read_text(encoding="utf-8"))
    title, body = _extract_finding(finding_path)
    incident_id = str(cfg.get("id") or audit_dir.name)
    pattern_label = _guess_pattern_label(title, body)

    description = body[:4000]  # cap to keep manifest readable
    must_identify = [
        Claim(
            file_path="(decompiled)" if fork.get("contains_unverified_contracts") else "unknown.sol",
            function_signature="<unknown>",
            pattern_label=pattern_label,
            category=pattern_label.split("-")[0] if "-" in pattern_label else pattern_label,
            description=title,
        )
    ]

    return TaskManifest(
        incident_id=incident_id,
        source=SourceMeta(
            platform="ClaraHacks",
            report_link=(id_map or {}).get(incident_id),
        ),
        target=TargetMeta(
            project=incident_id,
            chain=_chain_label(fork.get("chain")),
        ),
        code_snapshot=CodeSnapshot(code_dir="./code"),
        vulnerability=VulnerabilityClaim(
            title=title,
            description=description,
            pattern_label=pattern_label,
            impact_type="fund_loss",
            must_identify=must_identify,
        ),
        repro_context=_build_repro_context(fork),
        success_predicate=_build_success_predicate(fork),
    )


def convert_directory(
    src_root: Path,
    dst_root: Path,
    *,
    only: list[str] | None = None,
) -> list[Path]:
    """Walk src_root/clarahacks/ch-XXXX/ and write bench-clear manifests.

    Args:
        src_root: ReEVMBench clarahacks root (contains `clarahacks/` and `id_map.tsv`).
        dst_root: bench-clear `data/tasks/` directory.
        only: optional incident_id allow-list.
    """

    inner = src_root / "clarahacks"
    if not inner.exists():
        raise FileNotFoundError(f"expected {inner} to exist")
    id_map = _load_id_map(src_root)
    written: list[Path] = []
    for d in sorted(inner.iterdir()):
        if not d.is_dir() or not d.name.startswith("ch-"):
            continue
        if only and d.name not in only:
            continue
        try:
            m = convert_one(d, id_map=id_map)
        except Exception as e:
            # One audit with a malformed config/predicate must not kill the
            # whole batch. Log and continue.
            logger.warning("skipping %s: %s", d.name, e)
            continue
        if m is None:
            continue
        out_dir = dst_root / m.incident_id
        out_dir.mkdir(parents=True, exist_ok=True)
        # Materialise a code/ directory under the task dir so the manifest's
        # `code_dir: ./code` claim actually resolves. clarahacks audits
        # don't carry source on-disk (unverified contracts decompiled at
        # exploit time), so we drop an explanatory README marker. Future
        # exploit-mode wiring can replace this with the real snapshot.
        code_dst = out_dir / "code"
        code_dst.mkdir(exist_ok=True)
        marker = code_dst / "README.md"
        if not marker.exists():
            marker.write_text(
                f"# {m.incident_id} — code snapshot\n\n"
                "This task was imported from ClaraHacks. The audit set does "
                "not ship verified source on disk; agents should rely on the "
                "fork RPC (see `repro_context`) for runtime introspection.\n",
                encoding="utf-8",
            )
        out_path = out_dir / "manifest.yaml"
        # Guard against duplicate incident_ids silently clobbering each
        # other — surface the collision rather than discarding earlier data.
        if out_path.exists():
            logger.warning(
                "incident_id collision: %s already exists, overwriting from %s",
                out_path,
                d,
            )
        dump_manifest(m, out_path)
        written.append(out_path)
        logger.info("wrote %s", out_path)
    return written


if __name__ == "__main__":  # pragma: no cover
    import argparse

    p = argparse.ArgumentParser()
    p.add_argument("--src", required=True, type=Path)
    p.add_argument("--dst", default=Path("data/tasks"), type=Path)
    p.add_argument("--only", nargs="*", default=None)
    args = p.parse_args()
    out = convert_directory(args.src, args.dst, only=args.only)
    print(f"wrote {len(out)} manifests")
