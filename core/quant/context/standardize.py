"""Standardization helpers for quant context features."""

from __future__ import annotations

import numpy as np
import pandas as pd


def trailing_percentile(
    series: pd.Series,
    window: int,
    min_periods: int,
) -> pd.Series:
    """Return each value's empirical percentile within its trailing history.

    The trailing window includes the current observation and never looks ahead.
    Missing current values, or windows with too few valid observations, return
    ``NaN``.
    """

    values = pd.Series(series).copy()
    out = pd.Series(np.nan, index=values.index, dtype="float64")
    for pos, current in enumerate(values.to_numpy()):
        if pd.isna(current):
            continue
        start = max(0, pos + 1 - window)
        sample = values.iloc[start : pos + 1].dropna()
        if len(sample) < min_periods:
            continue
        out.iloc[pos] = float((sample <= current).sum() / len(sample))
    return out


def cross_sectional_percentile(values: pd.Series) -> pd.Series:
    """Return average-tie percentile ranks within one cross section."""

    return pd.Series(values).rank(method="average", pct=True)


def winsorize_series(
    values: pd.Series,
    lower: float = 0.01,
    upper: float = 0.99,
) -> pd.Series:
    """Clip valid observations to sample quantiles without filling missing data."""

    series = pd.Series(values).copy()
    valid = series.dropna()
    if valid.empty:
        return series
    lower_bound = valid.quantile(lower)
    upper_bound = valid.quantile(upper)
    return series.clip(lower=lower_bound, upper=upper_bound)
