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
