from __future__ import annotations

from datetime import date, timedelta

import numpy as np
import pandas as pd

from core.quant.data.adjustment import continuous_prices


def _series(days: int, adj_factors: list[float]) -> pd.DataFrame:
    start = date(2026, 1, 5)
    return pd.DataFrame(
        {
            "ts_code": ["600000.SH"] * days,
            "trade_date": [start + timedelta(days=i) for i in range(days)],
            "open": [10.0 + i for i in range(days)],
            "high": [10.5 + i for i in range(days)],
            "low": [9.5 + i for i in range(days)],
            "close": [10.2 + i for i in range(days)],
            "adj_factor": adj_factors,
        }
    )


def test_continuous_prices_use_same_day_factor() -> None:
    frame = _series(3, [1.0, 2.0, 4.0])

    result = continuous_prices(frame)

    assert list(result["continuous_close"]) == [10.2, 22.4, 48.8]
    assert list(result["continuous_open"]) == [10.0, 22.0, 48.0]
    assert list(result["continuous_high"]) == [10.5, 23.0, 50.0]
    assert list(result["continuous_low"]) == [9.5, 21.0, 46.0]


def test_truncated_series_matches_full_series_on_overlap() -> None:
    frame = _series(6, [1.0, 1.5, 2.0, 2.5, 3.0, 3.5])

    full = continuous_prices(frame)
    truncated = continuous_prices(frame.iloc[:3])

    for column in ("continuous_open", "continuous_high", "continuous_low", "continuous_close"):
        assert list(truncated[column]) == list(full[column].iloc[:3])


def test_future_factor_change_does_not_alter_history() -> None:
    frame = _series(6, [1.0, 1.5, 2.0, 2.5, 3.0, 3.5])
    original = continuous_prices(frame)

    frame.loc[5, "adj_factor"] = 100.0
    frame.loc[4, "adj_factor"] = 99.0
    mutated = continuous_prices(frame)

    np.testing.assert_allclose(
        mutated["continuous_close"].iloc[:4], original["continuous_close"].iloc[:4]
    )
    assert mutated["continuous_close"].iloc[4] != original["continuous_close"].iloc[4]


def test_missing_factor_yields_null_continuous_prices() -> None:
    frame = _series(3, [1.0, float("nan"), 2.0])

    result = continuous_prices(frame)

    assert result["continuous_close"].iloc[0] == 10.2
    assert pd.isna(result["continuous_close"].iloc[1])
    assert result["continuous_close"].iloc[2] == 24.4
