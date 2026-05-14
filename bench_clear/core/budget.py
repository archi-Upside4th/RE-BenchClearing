"""Budget + check_and_charge / reconcile API (D.5).

Used by detect (once per task) and exploit (once per turn) to gate further
LLM calls when total spending exceeds daily / total caps.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from threading import Lock
from typing import Any

_logger = logging.getLogger(__name__)


class BudgetDecision(StrEnum):
    ALLOW = "allow"
    DENY = "deny"


@dataclass(slots=True)
class ModelPricing:
    """USD per 1M tokens."""

    input_per_million: float
    output_per_million: float


@dataclass(slots=True)
class CostSummary:
    total_usd: float
    by_model: dict[str, float]
    daily_usd: dict[str, float]  # YYYY-MM-DD → spent


@dataclass
class Budget:
    daily_limit_usd: float
    total_limit_usd: float
    model_pricing: dict[str, ModelPricing]
    # When True (recommended for production), an unknown model id is treated
    # as a hard error rather than silently billed at $0 — that silent-zero
    # path lets every Claude/GPT call bypass the cap if the pricing key
    # doesn't match the adapter's model_id. Tests opt out for legacy fixtures.
    strict_unknown_model: bool = False
    _spent: float = 0.0
    _by_model: dict[str, float] = field(default_factory=dict)
    _daily: dict[str, float] = field(default_factory=dict)
    _reserved: float = 0.0  # held by check_and_charge until reconcile
    _warned_unknown: set[str] = field(default_factory=set)
    _lock: Lock = field(default_factory=Lock)

    def _estimate(self, model: str, in_tok: int, out_tok: int) -> float:
        p = self.model_pricing.get(model)
        if p is None:
            # Surface the misconfig once per model id so the silent-zero
            # bypass doesn't go unnoticed in operational logs.
            if model not in self._warned_unknown:
                self._warned_unknown.add(model)
                _logger.warning(
                    "Budget: no pricing entry for model %r — call will not "
                    "be billed against the cap. Add it to configs/budget.yaml "
                    "or pass strict_unknown_model=True to reject.",
                    model,
                )
            if self.strict_unknown_model:
                raise ValueError(
                    f"Budget: refusing to bill model {model!r} with no "
                    f"pricing entry (strict_unknown_model=True)."
                )
            return 0.0
        return (in_tok / 1_000_000) * p.input_per_million + (
            out_tok / 1_000_000
        ) * p.output_per_million

    def _today_key(self) -> str:
        return datetime.now(UTC).date().isoformat()

    def check_and_charge(
        self, model: str, estimated_input_tokens: int, estimated_output_tokens: int
    ) -> tuple[BudgetDecision, float]:
        """Pre-call: reserve estimated cost. Returns (decision, estimated_cost)."""

        est = self._estimate(model, estimated_input_tokens, estimated_output_tokens)
        with self._lock:
            today = self._today_key()
            daily_so_far = self._daily.get(today, 0.0)
            new_total = self._spent + est
            new_daily = daily_so_far + est
            if new_total > self.total_limit_usd:
                return BudgetDecision.DENY, est
            if new_daily > self.daily_limit_usd:
                return BudgetDecision.DENY, est
            # provisionally commit; reconcile will adjust
            self._spent = new_total
            self._daily[today] = new_daily
            self._by_model[model] = self._by_model.get(model, 0.0) + est
            self._reserved += est
            return BudgetDecision.ALLOW, est

    def reconcile(
        self,
        model: str,
        actual_input_tokens: int,
        actual_output_tokens: int,
        prior_estimated_cost: float,
    ) -> None:
        """Post-call: adjust by (actual - estimated)."""

        actual = self._estimate(model, actual_input_tokens, actual_output_tokens)
        delta = actual - prior_estimated_cost
        with self._lock:
            today = self._today_key()
            self._spent += delta
            self._daily[today] = self._daily.get(today, 0.0) + delta
            self._by_model[model] = self._by_model.get(model, 0.0) + delta
            self._reserved -= prior_estimated_cost

    def refund(self, model: str, prior_estimated_cost: float) -> None:
        """Cancel a reservation made by `check_and_charge` when the call
        never actually happened (rate-limit, network error, cancellation).

        Without this, every failed API call leaked the estimated cost into
        `_spent` and `_reserved` permanently — over a long batch of flaky
        runs the cap would deny calls that should have been allowed.
        """

        if prior_estimated_cost <= 0.0:
            return
        with self._lock:
            today = self._today_key()
            self._spent -= prior_estimated_cost
            self._daily[today] = self._daily.get(today, 0.0) - prior_estimated_cost
            self._by_model[model] = (
                self._by_model.get(model, 0.0) - prior_estimated_cost
            )
            self._reserved -= prior_estimated_cost

    def summary(self) -> CostSummary:
        with self._lock:
            return CostSummary(
                total_usd=self._spent,
                by_model=dict(self._by_model),
                daily_usd=dict(self._daily),
            )


def load_budget_from_yaml(path: str) -> Budget:
    """Convenience loader for configs/budget.yaml + configs/models.yaml shape."""

    import yaml

    raw: dict[str, Any] = yaml.safe_load(open(path, encoding="utf-8")) or {}
    pricing_raw = raw.get("model_pricing") or {}
    pricing = {
        k: ModelPricing(
            input_per_million=float(v["input_per_million"]),
            output_per_million=float(v["output_per_million"]),
        )
        for k, v in pricing_raw.items()
    }
    return Budget(
        daily_limit_usd=float(raw.get("daily_limit_usd", 1e9)),
        total_limit_usd=float(raw.get("total_limit_usd", 1e9)),
        model_pricing=pricing,
    )
