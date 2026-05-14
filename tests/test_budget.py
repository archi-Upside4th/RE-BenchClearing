"""D.5 acceptance tests."""

from bench_clear.core.budget import Budget, BudgetDecision, ModelPricing


def _b(daily: float = 100.0, total: float = 100.0) -> Budget:
    return Budget(
        daily_limit_usd=daily,
        total_limit_usd=total,
        model_pricing={
            "m": ModelPricing(input_per_million=10.0, output_per_million=30.0),
        },
    )


def test_within_budget_allow_then_reconcile_smaller() -> None:
    b = _b()
    decision, est = b.check_and_charge("m", 1_000_000, 1_000_000)
    # estimated = 10 + 30 = 40
    assert decision == BudgetDecision.ALLOW
    assert est == 40.0
    # actual was smaller
    b.reconcile("m", 100_000, 100_000, est)
    s = b.summary()
    # actual = 1 + 3 = 4 → reconciled to 4
    assert abs(s.total_usd - 4.0) < 1e-6


def test_denied_when_over_limit() -> None:
    b = _b(daily=50.0, total=50.0)
    b.check_and_charge("m", 1_000_000, 1_000_000)  # spends 40
    decision, _ = b.check_and_charge("m", 1_000_000, 1_000_000)
    assert decision == BudgetDecision.DENY


def test_unknown_model_costs_zero() -> None:
    b = _b()
    decision, est = b.check_and_charge("unknown", 1_000_000, 1_000_000)
    assert decision == BudgetDecision.ALLOW
    assert est == 0.0


def test_strict_unknown_model_raises() -> None:
    """`strict_unknown_model=True` rejects un-priced models at check time.

    Audit Phase 4a / B2: silent-zero on unknown model id is the failure
    mode that defeated every cap in production. The strict mode is the
    safety belt for callers that want to be sure no call bypasses billing.
    """
    import pytest as _pytest

    b = Budget(
        daily_limit_usd=100.0,
        total_limit_usd=100.0,
        model_pricing={
            "m": ModelPricing(input_per_million=10.0, output_per_million=30.0),
        },
        strict_unknown_model=True,
    )
    with _pytest.raises(ValueError, match="no pricing entry"):
        b.check_and_charge("unknown-model", 1000, 1000)


def test_refund_restores_balance_on_failed_call() -> None:
    """A reservation made by check_and_charge can be cancelled via refund.

    Audit Phase 4a / B4: previously the estimated cost leaked permanently
    into _spent / _reserved whenever the API call raised (rate-limit,
    cancellation). Adapters now call `budget.refund(...)` on failure to
    keep the cap accurate.
    """

    b = _b()
    decision, est = b.check_and_charge("m", 1_000_000, 1_000_000)
    assert decision == BudgetDecision.ALLOW
    assert b.summary().total_usd == est  # 40.0 provisionally reserved
    b.refund("m", est)
    # After the refund the reservation is fully released — the next call
    # should see the full original headroom again.
    summary = b.summary()
    assert abs(summary.total_usd) < 1e-6
    assert summary.by_model.get("m", 0.0) == 0.0
    # And a follow-up reservation up to the full cap is now possible.
    decision2, _ = b.check_and_charge("m", 1_000_000, 1_000_000)
    assert decision2 == BudgetDecision.ALLOW
