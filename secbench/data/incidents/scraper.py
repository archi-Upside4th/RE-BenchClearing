"""Skeletons for fetching incident metadata via Etherscan.

Real curation happens by hand; this module just enforces rate-limits and
caches results.
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass
from pathlib import Path

import httpx
import yaml

_RATE_LIMIT_PER_SEC = 5
_CACHE_DIR = Path("data/_etherscan_cache")


@dataclass(slots=True)
class EtherscanConfig:
    api_key: str
    base_url: str = "https://api.etherscan.io/v2/api"


def load_etherscan_config(path: str = "configs/etherscan.yaml") -> EtherscanConfig:
    p = Path(path)
    if p.exists():
        raw = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    else:
        raw = {}
    key = os.environ.get("ETHERSCAN_API_KEY") or raw.get("api_key")
    if not key:
        raise RuntimeError("ETHERSCAN_API_KEY not set (env or configs/etherscan.yaml)")
    return EtherscanConfig(
        api_key=key, base_url=raw.get("base_url") or "https://api.etherscan.io/v2/api"
    )


class EtherscanClient:
    def __init__(self, cfg: EtherscanConfig) -> None:
        self.cfg = cfg
        self._last_call = 0.0
        _CACHE_DIR.mkdir(parents=True, exist_ok=True)

    def _wait_for_slot(self) -> None:
        elapsed = time.monotonic() - self._last_call
        min_gap = 1.0 / _RATE_LIMIT_PER_SEC
        if elapsed < min_gap:
            time.sleep(min_gap - elapsed)
        self._last_call = time.monotonic()

    def _cached(self, key: str) -> dict | None:
        p = _CACHE_DIR / f"{key}.json"
        if not p.exists():
            return None
        return json.loads(p.read_text())

    def _store(self, key: str, value: dict) -> None:
        p = _CACHE_DIR / f"{key}.json"
        p.write_text(json.dumps(value, indent=2))

    def get_source(self, chainid: int, address: str) -> dict:
        key = f"{chainid}-{address.lower()}-source"
        cached = self._cached(key)
        if cached is not None:
            return cached
        self._wait_for_slot()
        r = httpx.get(
            self.cfg.base_url,
            params={
                "chainid": chainid,
                "module": "contract",
                "action": "getsourcecode",
                "address": address,
                "apikey": self.cfg.api_key,
            },
            timeout=30,
        )
        data = r.json()
        self._store(key, data)
        return data

    def get_transaction(self, chainid: int, tx_hash: str) -> dict:
        key = f"{chainid}-{tx_hash.lower()}-tx"
        cached = self._cached(key)
        if cached is not None:
            return cached
        self._wait_for_slot()
        r = httpx.get(
            self.cfg.base_url,
            params={
                "chainid": chainid,
                "module": "proxy",
                "action": "eth_getTransactionByHash",
                "txhash": tx_hash,
                "apikey": self.cfg.api_key,
            },
            timeout=30,
        )
        data = r.json()
        self._store(key, data)
        return data
