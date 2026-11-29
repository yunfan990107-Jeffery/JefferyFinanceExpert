import math

import numpy as np
import pandas as pd

from core.quant.context.standardize import (
    cross_sectional_percentile,
    trailing_percentile,
    winsorize_series,
)


def test_trailing_percentile_uses_only_historical_tail_window():
    base = pd.Series([1.0, 2.0, 3.0, 100.0, 4.0])
    changed_future = base.copy()
    changed_future.iloc[3] = 10_000.0

    result = trailing_percentile(base, window=3, min_periods=2)
    changed = trailing_percentile(changed_future, window=3, min_periods=2)

    assert math.isnan(result.iloc[0])
    assert result.iloc[1] == 1.0
    assert result.iloc[2] == 1.0
    pd.testing.assert_series_equal(result.iloc[:3], changed.iloc[:3])
    assert result.iloc[4] == 2 / 3


def test_trailing_percentile_handles_ties_and_current_na():
    result = trailing_percentile(
        pd.Series([1.0, 2.0, 2.0, np.nan, 3.0]),
        window=5,
        min_periods=2,
    )

    assert result.iloc[1] == 1.0
    assert result.iloc[2] == 1.0
    assert math.isnan(result.iloc[3])
    assert result.iloc[4] == 1.0


def test_cross_sectional_percentile_keeps_na_and_averages_ties():
    result = cross_sectional_percentile(pd.Series([10.0, 30.0, 30.0, np.nan]))

    expected = pd.Series([1 / 3, 5 / 6, 5 / 6, np.nan])
    pd.testing.assert_series_equal(result, expected)


def test_winsorize_series_clips_with_sample_quantiles_without_filling_na():
    values = pd.Series([0.0, 10.0, 20.0, 1000.0, np.nan])

    result = winsorize_series(values, lower=0.25, upper=0.75)

    expected = pd.Series([7.5, 10.0, 20.0, 265.0, np.nan])
    pd.testing.assert_series_equal(result, expected)
