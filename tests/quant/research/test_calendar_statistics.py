import numpy as np
import pandas as pd
import pytest

from core.quant.research.calendar_statistics import (
    calendar_bootstrap,
    calendar_group_difference,
    holm_adjust,
)


def test_sparse_dates_preserve_exchange_calendar():
    calendar = pd.bdate_range('2020-01-01', periods=100)
    series = pd.Series([1., 3., 5.], index=calendar[[0, 40, 90]])
    result = calendar_bootstrap(series, calendar, samples=100, seed=7)
    assert result['calendar_dates'] == 100
    assert result['observed_dates'] == 3
    assert result['estimate'] == 3
    assert result['valid_draws'] <= 100
    assert result == calendar_bootstrap(series, calendar, samples=100, seed=7)


def test_event_weight_is_not_date_weight():
    calendar = pd.bdate_range('2020-01-01', periods=30)
    values = pd.Series([1., 3.], index=calendar[:2])
    weights = pd.Series([9., 1.], index=calendar[:2])
    assert calendar_bootstrap(values, calendar)['estimate'] == 2
    assert calendar_bootstrap(values, calendar, weights=weights)['estimate'] == pytest.approx(1.2)


def test_missing_and_invalid_calendar():
    dates = pd.bdate_range('2020-01-01', periods=30)
    result = calendar_bootstrap(pd.Series(np.nan, index=dates), dates)
    assert result['status'] == 'insufficient_data'
    assert result['valid_draws'] == 0
    with pytest.raises(ValueError):
        calendar_bootstrap(pd.Series([1], index=dates[:1]), dates[::-1])


def test_holm_preserves_missing_hypotheses():
    assert holm_adjust([.01, .04, .03]) == pytest.approx([.03, .06, .06])
    result = holm_adjust([.01, np.nan, .03])
    assert result[0] == .03
    assert np.isnan(result[1])
    assert result[2] == .06


def test_calendar_group_difference_compares_extremes_across_different_dates():
    calendar = pd.bdate_range("2020-01-01", periods=30)
    values = pd.Series(np.arange(30, dtype=float), index=calendar)
    groups = pd.Series([1] * 10 + [3] * 10 + [5] * 10, index=calendar, dtype="Int64")
    result = calendar_group_difference(values, groups, calendar, samples=100, seed=7)
    assert result["estimate"] == pytest.approx(20.0)
    assert result["low_dates"] == 10
    assert result["high_dates"] == 10
    assert result["observed_dates"] == 20
    assert result["comparison_mode"] == "across_dates"
