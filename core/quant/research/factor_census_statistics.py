"""Pure statistics used by the D6 factor census."""
from __future__ import annotations

from collections.abc import Sequence

import numpy as np
import pandas as pd


def leave_one_out_excess(
    frame: pd.DataFrame,
    *,
    outcome: str,
    groups: Sequence[str],
) -> pd.Series:
    """Subtract the mean of the *other* finite observations in each stratum."""
    required = {outcome, *groups}
    missing = required.difference(frame.columns)
    if missing:
        raise ValueError(f"missing leave-one-out columns: {sorted(missing)}")
    values = pd.to_numeric(frame[outcome], errors="coerce")
    valid = values.notna()
    keys = [frame[column] for column in groups]
    totals = values.where(valid, 0.0).groupby(keys, dropna=False).transform("sum")
    counts = valid.astype("int64").groupby(keys, dropna=False).transform("sum")
    control_count = counts - valid.astype("int64")
    control_mean = (totals - values.where(valid, 0.0)) / control_count.replace(0, np.nan)
    result = values - control_mean
    result.loc[~valid | control_count.le(0)] = np.nan
    result.name = f"{outcome}_excess"
    return result


def benjamini_hochberg(p_values: Sequence[float]) -> np.ndarray:
    """Return BH-FDR adjusted p-values while preserving missing positions."""
    values = np.asarray(p_values, dtype=float)
    result = np.full(len(values), np.nan, dtype=float)
    finite_positions = np.flatnonzero(np.isfinite(values))
    if not len(finite_positions):
        return result
    finite = values[finite_positions]
    if np.any((finite < 0) | (finite > 1)):
        raise ValueError("p-values must be between zero and one")
    order = np.argsort(finite, kind="stable")
    ranked = finite[order]
    adjusted = ranked * len(ranked) / np.arange(1, len(ranked) + 1)
    adjusted = np.minimum.accumulate(adjusted[::-1])[::-1].clip(0.0, 1.0)
    restored = np.empty_like(adjusted)
    restored[order] = adjusted
    result[finite_positions] = restored
    return result


def daily_rank_ic(
    frame: pd.DataFrame,
    *,
    factor: str,
    target: str,
    date_column: str = "trade_date",
    minimum: int = 3,
) -> pd.Series:
    required = {factor, target, date_column}
    missing = required.difference(frame.columns)
    if missing:
        raise ValueError(f"missing rank IC columns: {sorted(missing)}")
    work = frame.loc[:, [date_column, factor, target]].copy()
    work[date_column] = pd.to_datetime(work[date_column])
    work[factor] = pd.to_numeric(work[factor], errors="coerce")
    work[target] = pd.to_numeric(work[target], errors="coerce")

    def correlation(day: pd.DataFrame) -> float:
        clean = day.dropna(subset=[factor, target])
        if len(clean) < minimum or clean[factor].nunique() < 2 or clean[target].nunique() < 2:
            return np.nan
        return float(clean[factor].rank(method="average").corr(clean[target].rank(method="average")))

    result = work.groupby(date_column, sort=True, group_keys=False).apply(
        correlation,
        include_groups=False,
    )
    result = result.dropna().astype(float)
    result.name = "rank_ic"
    return result


def daily_quantile_spread(
    frame: pd.DataFrame,
    *,
    factor: str,
    target: str,
    neutral_groups: Sequence[str] = (),
    date_column: str = "trade_date",
    quantiles: int = 5,
) -> pd.Series:
    if quantiles < 2:
        raise ValueError("quantiles must be at least two")
    required = {factor, target, date_column, *neutral_groups}
    missing = required.difference(frame.columns)
    if missing:
        raise ValueError(f"missing quantile columns: {sorted(missing)}")
    work = frame.loc[:, list(required)].copy()
    work[date_column] = pd.to_datetime(work[date_column])
    work[factor] = pd.to_numeric(work[factor], errors="coerce")
    work[target] = pd.to_numeric(work[target], errors="coerce")
    work = work.dropna(subset=[factor, target, *neutral_groups])
    group_columns = [date_column, *neutral_groups]
    ranks = work.groupby(group_columns, observed=True)[factor].rank(
        method="average",
        pct=True,
    )
    work["_quantile"] = np.ceil(ranks * quantiles).clip(1, quantiles).astype("int8")
    daily = work.groupby([date_column, "_quantile"], observed=True)[target].mean().unstack()
    if 1 not in daily or quantiles not in daily:
        return pd.Series(dtype=float, name="q_high_minus_low")
    result = (daily[quantiles] - daily[1]).dropna()
    result.name = "q_high_minus_low"
    return result


def freeze_direction(discovery_effect: float) -> int:
    if not np.isfinite(discovery_effect):
        raise ValueError("discovery effect must be finite")
    if discovery_effect == 0:
        raise ValueError("discovery effect must be non-zero")
    return 1 if discovery_effect > 0 else -1

