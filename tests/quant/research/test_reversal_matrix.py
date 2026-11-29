from __future__ import annotations

from datetime import date

import pandas as pd

from core.quant.contracts import Fill, OrderRequest, OrderSide
from core.quant.research.reversal_matrix import (
    add_signal_dates,
    attach_signal_features,
    build_execution_comparison,
    passes_c_gate,
    reversal_strategy_matrix,
    segment_feature_rows,
    write_strategy_snapshots,
)
from core.quant.strategy.loader import load_strategy


def test_reversal_matrix_contains_exactly_six_independent_specs() -> None:
    specs = reversal_strategy_matrix()

    assert [spec.strategy_id for spec in specs] == [
        "b1_v2__next_open",
        "b1_v3__same_close",
        "b1_v3__next_open",
        "double5_v1__next_open",
        "double5_v2__same_close",
        "double5_v2__next_open",
    ]
    assert all(spec.exit_profile == "zg_3221_v1" for spec in specs)
    assert all(len(spec.factors) == 1 for spec in specs)


def test_same_close_specs_keep_next_open_exits() -> None:
    specs = {spec.strategy_id: spec for spec in reversal_strategy_matrix()}

    for strategy_id in ("b1_v3__same_close", "double5_v2__same_close"):
        spec = specs[strategy_id]
        assert spec.execution.effective_entry_fill_at == "same_close"
        assert spec.execution.effective_exit_fill_at == "next_open"


def test_next_open_specs_use_next_open_for_both_sides() -> None:
    for spec in reversal_strategy_matrix():
        if spec.strategy_id.endswith("__next_open"):
            assert spec.execution.effective_entry_fill_at == "next_open"
            assert spec.execution.effective_exit_fill_at == "next_open"


def test_strategy_snapshots_are_loadable(tmp_path) -> None:
    paths = write_strategy_snapshots(tmp_path)

    assert len(paths) == 6
    for path in paths:
        assert load_strategy(path).strategy_id == path.parent.name


def test_add_signal_dates_joins_by_entry_order_id() -> None:
    orders = [
        OrderRequest(
            "buy-1",
            "600000.SH",
            OrderSide.BUY,
            date(2024, 1, 2),
            date(2024, 1, 3),
            100,
        ),
        OrderRequest(
            "buy-2",
            "000001.SZ",
            OrderSide.BUY,
            date(2024, 1, 2),
            date(2024, 1, 3),
            100,
        ),
    ]
    fills = [
        Fill("buy-1", "600000.SH", OrderSide.BUY, date(2024, 1, 3), 100, 10, 5, 0, 0, 0),
        Fill("buy-2", "000001.SZ", OrderSide.BUY, date(2024, 1, 3), 100, 12, 5, 0, 0, 0),
    ]
    trades = [
        {"ts_code": "600000.SH", "entry_date": "2024-01-03"},
        {"ts_code": "000001.SZ", "entry_date": "2024-01-03"},
    ]

    enriched = add_signal_dates(trades, orders, fills)

    assert [row["signal_date"] for row in enriched] == [
        "2024-01-02",
        "2024-01-02",
    ]
    assert [row["entry_order_id"] for row in enriched] == ["buy-1", "buy-2"]


def test_attach_signal_features_uses_signal_date_not_fill_date() -> None:
    trades = [
        {
            "ts_code": "600000.SH",
            "entry_date": "2024-01-03",
            "signal_date": "2024-01-02",
        }
    ]
    factors = pd.DataFrame(
        {
            "ts_code": ["600000.SH", "600000.SH"],
            "trade_date": [date(2024, 1, 2), date(2024, 1, 3)],
            "zg.b1.v3.impulse_gain_pct": [18.0, 99.0],
        }
    )

    enriched = attach_signal_features(
        trades,
        factors,
        ["zg.b1.v3.impulse_gain_pct"],
    )

    assert enriched[0]["impulse_gain_pct"] == 18.0


def test_feature_segments_include_robust_event_metrics() -> None:
    trades = [
        {
            "volume_ratio_vs_prior_5": 1.1 + index * 0.01,
            "net_pnl": 100.0 if index % 2 == 0 else -50.0,
            "return_pct": 2.0 if index % 2 == 0 else -1.0,
            "holding_days": 3,
        }
        for index in range(30)
    ]

    rows = segment_feature_rows("double5_v2__next_open", trades)
    row = next(item for item in rows if item["feature"] == "volume_ratio_vs_prior_5")

    assert row["event_count"] == 10
    assert row["win_rate"] == 0.5
    assert 0.0 < row["win_rate_lower_bound"] < 0.5
    assert row["profit_factor"] == 2.0
    assert row["insufficient_sample"] is True


def test_execution_comparison_pairs_same_signal_across_fill_models() -> None:
    comparisons = [
        {
            "strategy_id": "b1_v3__same_close",
            "signal_count": 10.0,
            "buy_event_count": 9.0,
            "closed_event_count": 8.0,
            "event_win_rate": 0.50,
            "average_event_return": 1.2,
            "event_profit_factor": 1.3,
        },
        {
            "strategy_id": "b1_v3__next_open",
            "signal_count": 10.0,
            "buy_event_count": 8.0,
            "closed_event_count": 7.0,
            "event_win_rate": 0.40,
            "average_event_return": 0.5,
            "event_profit_factor": 1.1,
        },
    ]
    trades = {
        "b1_v3__same_close": [
            {"ts_code": "600000.SH", "signal_date": "2024-01-02", "entry_price": 10.0}
        ],
        "b1_v3__next_open": [
            {"ts_code": "600000.SH", "signal_date": "2024-01-02", "entry_price": 10.2}
        ],
    }

    row = build_execution_comparison(comparisons, trades)[0]

    assert row["strategy_family"] == "b1_v3"
    assert row["average_entry_gap_pct"] == 2.0
    assert row["average_event_return_delta"] == -0.7
    assert row["same_close_label"] == "optimistic_same_close"
    assert row["next_open_label"] == "executable_next_open_proxy"


def test_c_gate_requires_positive_expectancy_profit_factor_win_rate_and_sample() -> None:
    passing = {
        "average_event_return": 0.1,
        "event_profit_factor": 1.10,
        "event_win_rate": 0.45,
        "closed_event_count": 100,
    }

    assert passes_c_gate(passing) is True
    assert passes_c_gate({**passing, "average_event_return": 0.0}) is False
    assert passes_c_gate({**passing, "event_profit_factor": 1.09}) is False
