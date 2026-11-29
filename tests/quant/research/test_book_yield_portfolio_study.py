from __future__ import annotations

import pandas as pd

from core.quant.research.book_yield_portfolio_study import (
    compound_metrics,
    select_portfolio,
)


def test_selector_enforces_industry_cap_and_is_deterministic() -> None:
    frame = pd.DataFrame(
        {
            "ts_code": [f"A{i}" for i in range(4)] + [f"B{i}" for i in range(4)],
            "industry": ["A"] * 4 + ["B"] * 4,
            "factor_score": [1.0, 0.99, 0.98, 0.97, 1.0, 0.99, 0.98, 0.97],
            "slot_return": range(8),
        }
    )

    first = select_portfolio(frame, pd.Timestamp("2026-01-06"), holdings=4, industry_cap=2)
    second = select_portfolio(frame, pd.Timestamp("2026-01-06"), holdings=4, industry_cap=2)

    assert first.ts_code.tolist() == second.ts_code.tolist()
    assert len(first) == 4
    assert first.groupby("industry").size().max() == 2


def test_compound_metrics_uses_non_overlapping_period_returns() -> None:
    returns = pd.Series([10.0, -5.0, 2.0])

    metrics = compound_metrics(returns, periods_per_year=12.0)

    assert metrics["cumulative_return_pct"] == pytest.approx((1.1 * 0.95 * 1.02 - 1) * 100)
    assert metrics["win_rate"] == pytest.approx(2 / 3)
    assert metrics["profit_factor"] == pytest.approx(12 / 5)


import pytest
