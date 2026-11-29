"""D27 稳健性审计纯函数测试。"""

from __future__ import annotations

import numpy as np
import pandas as pd

from core.quant.research.strategy_one_d27 import (
    resolve_historical_industries,
    concentration_metrics,
    evaluate_robustness,
    moving_block_bootstrap,
)


def test_concentration_metrics_report_top_trade_dependence() -> None:
    trades = pd.DataFrame({"net_pnl": [40.0, 30.0, 20.0, 10.0, -20.0]})

    result = concentration_metrics(trades)

    assert result["total_net_pnl"] == 80.0
    assert result["top_1_share_total_net_pnl"] == 0.5
    assert result["remaining_net_pnl_after_top_1"] == 40.0


def test_moving_block_bootstrap_is_deterministic() -> None:
    returns = pd.Series(np.tile([0.01, -0.005, 0.002], 100))

    first = moving_block_bootstrap(returns, block_size=20, samples=50, seed=7)
    second = moving_block_bootstrap(returns, block_size=20, samples=50, seed=7)

    pd.testing.assert_frame_equal(first, second)
    assert set(first.columns) == {"annualized_return", "sharpe", "max_drawdown"}


def test_robustness_requires_every_frozen_gate() -> None:
    metrics = {
        "discovery_annualized_return": 0.15,
        "confirmation_annualized_return": 0.14,
        "final_annualized_return": 0.16,
        "positive_trade_pnl_years": 10,
        "year_count": 11,
        "top_1_share_total_net_pnl": 0.20,
        "top_5_share_total_net_pnl": 0.40,
        "top_10_share_total_net_pnl": 0.60,
        "remaining_net_pnl_after_top_10": 1.0,
        "max_industry_share_positive_pnl": 0.20,
        "bootstrap_annualized_return_q10": 0.05,
        "bootstrap_probability_annualized_gt_10pct": 0.60,
    }

    assert evaluate_robustness(metrics)["passed"]
    metrics["top_10_share_total_net_pnl"] = 0.71
    assert not evaluate_robustness(metrics)["passed"]


def test_historical_industry_resolution_normalizes_datetime_boundaries() -> None:
    trades = pd.DataFrame(
        {
            "ts_code": ["600000.SH", "600000.SH"],
            "signal_date": ["2024-01-09", "2024-01-10"],
        }
    )
    intervals = pd.DataFrame(
        {
            "ts_code": ["600000.SH", "600000.SH"],
            "index_code": ["OLD", "NEW"],
            "in_date": pd.to_datetime(["2020-01-01", "2024-01-10"]),
            "out_date": pd.to_datetime(["2024-01-10", None]),
        }
    )

    result = resolve_historical_industries(intervals, trades)

    assert result.tolist() == ["OLD", "NEW"]
