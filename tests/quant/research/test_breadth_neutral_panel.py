import numpy as np
import pandas as pd
import pytest

from core.quant.research.breadth_neutral_panel import (
    attach_contemporaneous_strata,
    attach_frozen_breadth_gate,
    frozen_training_quantile,
    matched_control_target,
)


def test_frozen_breadth_gate_ignores_test_and_future_values():
    frame = pd.DataFrame({
        "signal_date": pd.to_datetime([
            "2020-01-02", "2020-01-03", "2021-01-04", "2021-01-05",
            "2022-01-04", "2022-01-05",
        ]),
        "advancer_ratio": [0.1, 0.3, 0.5, 0.7, 0.2, 0.9],
    })
    first = attach_frozen_breadth_gate(frame, test_year=2022, quantile=0.5)
    changed = frame.copy()
    changed.loc[changed.signal_date.dt.year >= 2022, "advancer_ratio"] = [0.0, 1.0]
    second = attach_frozen_breadth_gate(changed, test_year=2022, quantile=0.5)
    assert first.breadth_threshold.nunique() == 1
    assert first.breadth_threshold.iloc[0] == pytest.approx(0.4)
    assert first.breadth_threshold.iloc[0] == second.breadth_threshold.iloc[0]
    assert first.breadth_gate.tolist() == [False, True]
    assert second.breadth_gate.tolist() == [False, True]


def test_training_quantile_counts_each_market_date_once():
    frame = pd.DataFrame({
        "signal_date": pd.to_datetime(["2020-01-02", "2020-01-02", "2021-01-04"]),
        "advancer_ratio": [0.2, 0.2, 0.8],
    })
    assert frozen_training_quantile(
        frame, "advancer_ratio", test_year=2022, quantile=0.5
    ) == pytest.approx(0.5)


def test_strata_are_computed_on_each_dates_full_universe():
    frame = pd.DataFrame({
        "signal_date": pd.to_datetime(["2022-01-04"] * 6 + ["2022-01-05"] * 3),
        "ts_code": [f"s{i}" for i in range(9)],
        "total_mv": [1, 2, 3, 4, 5, 6, 100, 200, 300],
        "liquidity": [6, 5, 4, 3, 2, 1, 10, 20, 30],
    })
    result = attach_contemporaneous_strata(frame)
    assert result.loc[:5, "size_tercile"].tolist() == [1, 1, 2, 2, 3, 3]
    assert result.loc[:5, "liquidity_tercile"].tolist() == [3, 3, 2, 2, 1, 1]
    assert result.loc[6:, "size_tercile"].tolist() == [1, 2, 3]


def test_matched_target_uses_only_non_signal_same_stratum_controls():
    date = pd.Timestamp("2022-01-04")
    universe = pd.DataFrame({
        "signal_date": [date] * 7,
        "ts_code": ["target", "same", "other_signal", "industry", "size", "liq", "same2"],
        "industry": ["I1", "I1", "I1", "I2", "I1", "I1", "I1"],
        "total_mv": [2, 2, 2, 2, 100, 2, 2],
        "liquidity": [2, 2, 2, 2, 2, 100, 2],
        "complete": [5.0, 1.0, 99.0, 99.0, 99.0, 99.0, 3.0],
        "is_signal": [True, False, True, False, False, False, False],
    })
    signals = universe.loc[universe.ts_code.eq("target"), [
        "signal_date", "ts_code", "industry", "complete",
    ]]
    result = matched_control_target(signals, universe)
    assert result.matched_control_count.iloc[0] == 2
    assert result.matched_control_mean.iloc[0] == pytest.approx(2.0)
    assert result.matched_excess.iloc[0] == pytest.approx(3.0)


def test_matched_target_is_missing_when_no_control_exists():
    date = pd.Timestamp("2022-01-04")
    universe = pd.DataFrame({
        "signal_date": [date], "ts_code": ["target"], "industry": ["I1"],
        "total_mv": [2.0], "liquidity": [2.0], "complete": [5.0],
        "is_signal": [True],
    })
    signals = universe[["signal_date", "ts_code", "industry", "complete"]]
    result = matched_control_target(signals, universe)
    assert result.matched_control_count.iloc[0] == 0
    assert np.isnan(result.matched_control_mean.iloc[0])
    assert np.isnan(result.matched_excess.iloc[0])
