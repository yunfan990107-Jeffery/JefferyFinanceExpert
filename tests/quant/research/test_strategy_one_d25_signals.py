"""D25 退出信号的点时特征与边界测试。"""

from __future__ import annotations

from datetime import date, timedelta

import numpy as np
import pandas as pd

from core.quant.research.strategy_one_d25_signals import (
    EXIT_SIGNAL_CANDIDATES,
    prepare_exit_signal_frame,
    signal_flags,
)


def _bars(count: int = 80) -> pd.DataFrame:
    closes = np.linspace(10.0, 14.0, count)
    return pd.DataFrame(
        {
            "ts_code": ["600000.SH"] * count,
            "trade_date": [date(2024, 1, 1) + timedelta(days=i) for i in range(count)],
            "continuous_open": closes - 0.05,
            "continuous_high": closes + 0.20,
            "continuous_low": closes - 0.20,
            "continuous_close": closes,
            "volume_shares": [1_000_000.0] * count,
        }
    )


def test_candidate_set_and_feature_columns_are_frozen() -> None:
    assert EXIT_SIGNAL_CANDIDATES == (
        "peak_drawdown_4",
        "ma5_macd_bearish",
        "dif_decay_3",
        "distribution_cluster_2of5",
    )

    result = prepare_exit_signal_frame(_bars())

    assert {
        "__ma5",
        "__dif",
        "__dea",
        "__prior_volume5",
        "__close_location",
        "__distribution_day",
        "__distribution_count5",
    }.issubset(result.columns)
    assert result.iloc[:59]["__dif"].isna().all()
    assert result.iloc[59:]["__dif"].notna().all()


def _signal_frame() -> pd.DataFrame:
    closes = [10.0, 10.5, 11.2, 11.5, 12.0, 11.8, 11.7, 11.5]
    return pd.DataFrame(
        {
            "continuous_open": [10.0] * 8,
            "continuous_close": closes,
            "__ma5": [10.0, 10.2, 10.5, 10.8, 11.0, 11.6, 11.65, 11.6],
            "__dif": [0.1, 0.2, 0.4, 0.6, 0.8, 0.7, 0.6, 0.5],
            "__dea": [0.1, 0.15, 0.3, 0.5, 0.7, 0.65, 0.58, 0.55],
            "__distribution_count5": [0.0, 0.0, 0.0, 0.0, 1.0, 1.0, 1.0, 2.0],
        }
    )


def test_signal_flags_apply_activation_and_all_frozen_boundaries() -> None:
    frame = _signal_frame()

    flags = signal_flags(frame, entry_index=0, current_index=7)

    assert flags == {
        "peak_drawdown_4": True,
        "ma5_macd_bearish": True,
        "dif_decay_3": True,
        "distribution_cluster_2of5": True,
    }


def test_signal_flags_require_eight_percent_peak_and_current_profit() -> None:
    frame = _signal_frame()
    frame.loc[:, "continuous_close"] = [10.0, 10.1, 10.2, 10.3, 10.4, 10.3, 10.2, 10.1]

    assert not any(signal_flags(frame, 0, 7).values())

    frame.loc[4, "continuous_close"] = 12.0
    frame.loc[7, "continuous_close"] = 9.9
    assert not any(signal_flags(frame, 0, 7).values())


def test_appending_future_rows_does_not_change_historical_features() -> None:
    bars = _bars(85)
    short = prepare_exit_signal_frame(bars.iloc[:80])
    full = prepare_exit_signal_frame(bars)
    columns = [
        "__ma5",
        "__dif",
        "__dea",
        "__prior_volume5",
        "__close_location",
        "__distribution_day",
        "__distribution_count5",
    ]

    pd.testing.assert_frame_equal(
        short[columns].reset_index(drop=True),
        full.iloc[:80][columns].reset_index(drop=True),
    )
