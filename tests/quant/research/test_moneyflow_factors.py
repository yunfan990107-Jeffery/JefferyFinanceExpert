from __future__ import annotations

import pandas as pd
import pytest

from core.quant.research.moneyflow_factors import (
    FACTOR_IDS,
    compute_moneyflow_factors,
)


def _row(code: str, when: str, large_net: float, small_net: float) -> dict:
    # Gross classified amount is always 200.  Medium orders balance to zero.
    return {
        "ts_code": code,
        "trade_date": pd.Timestamp(when),
        "buy_sm_amount": 25.0 + small_net / 2,
        "sell_sm_amount": 25.0 - small_net / 2,
        "buy_md_amount": 25.0,
        "sell_md_amount": 25.0,
        "buy_lg_amount": 25.0 + large_net / 4,
        "sell_lg_amount": 25.0 - large_net / 4,
        "buy_elg_amount": 25.0 + large_net / 4,
        "sell_elg_amount": 25.0 - large_net / 4,
    }


def test_moneyflow_factors_use_only_current_and_prior_rows() -> None:
    dates = pd.bdate_range("2026-01-05", periods=5)
    frame = pd.DataFrame(
        [_row("600000.SH", str(day.date()), 20.0, -10.0) for day in dates]
        + [_row("000001.SZ", str(day.date()), -20.0, 10.0) for day in dates]
    )

    result = compute_moneyflow_factors(frame)
    last = result.loc[
        result.ts_code.eq("600000.SH") & result.trade_date.eq(dates[-1])
    ].iloc[0]

    assert set(FACTOR_IDS).issubset(result.columns)
    assert last.large_imbalance_1 == pytest.approx(0.10)
    assert last.large_imbalance_5 == pytest.approx(0.10)
    assert last.small_imbalance_5 == pytest.approx(-0.05)
    assert last.size_spread_5 == pytest.approx(0.15)
    assert last.large_persistence_5 == pytest.approx(1.0)
    assert result.loc[result.ts_code.eq("600000.SH"), "large_imbalance_5"].iloc[:4].isna().all()


def test_moneyflow_factors_reject_duplicate_stock_dates() -> None:
    row = _row("600000.SH", "2026-01-05", 20.0, -10.0)

    with pytest.raises(ValueError, match="unique"):
        compute_moneyflow_factors(pd.DataFrame([row, row]))
