"""Pure scoring and walk-forward statistics for D3 signal quality."""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from core.quant.research.signal_quality_catalog import LOW_HEAT_IDS


@dataclass(frozen=True)
class WalkForwardFold:
    test_year: int
    train_index: pd.Index
    test_index: pd.Index


def score_low_heat(frame: pd.DataFrame, *, minimum_members: int = 4) -> pd.Series:
    missing = set(LOW_HEAT_IDS).difference(frame.columns)
    if missing:
        raise ValueError(f"missing low-heat features: {sorted(missing)}")
    if "signal_date" not in frame:
        raise ValueError("signal_date is required")
    if not 1 <= minimum_members <= len(LOW_HEAT_IDS):
        raise ValueError("minimum_members is outside the score width")
    dates = pd.to_datetime(frame.signal_date)
    ranks = pd.DataFrame(index=frame.index)
    for feature_id in LOW_HEAT_IDS:
        numeric = pd.to_numeric(frame[feature_id], errors="coerce")
        ranks[feature_id] = numeric.groupby(dates).rank(
            pct=True, ascending=False, method="average"
        )
    result = ranks.mean(axis=1, skipna=True)
    result.loc[ranks.notna().sum(axis=1) < minimum_members] = np.nan
    result.name = "low_heat_score"
    return result


def assign_frozen_tail(
    score: pd.Series,
    training_score: pd.Series,
    *,
    tail: float = .20,
) -> pd.Series:
    if not 0 < tail < .5:
        raise ValueError("tail must be between zero and one half")
    training = pd.to_numeric(training_score, errors="coerce").replace(
        [np.inf, -np.inf], np.nan
    ).dropna()
    if len(training) < 5:
        raise ValueError("at least five finite training scores are required")
    low, high = training.quantile([tail, 1 - tail])
    numeric = pd.to_numeric(score, errors="coerce")
    result = pd.Series(pd.NA, index=score.index, dtype="string")
    finite = numeric.notna()
    result.loc[finite] = "middle"
    result.loc[finite & numeric.le(low)] = "low"
    result.loc[finite & numeric.ge(high)] = "high"
    result.name = "score_group"
    return result


def expanding_year_folds(
    frame: pd.DataFrame,
    *,
    first_test_year: int = 2021,
    date_column: str = "signal_date",
) -> list[WalkForwardFold]:
    if date_column not in frame:
        raise ValueError(f"missing date column: {date_column}")
    dates = pd.to_datetime(frame[date_column], errors="coerce")
    years = sorted(int(year) for year in dates.dt.year.dropna().unique() if year >= first_test_year)
    folds = []
    for year in years:
        train_index = frame.index[dates.dt.year.lt(year)]
        test_index = frame.index[dates.dt.year.eq(year)]
        if len(train_index) and len(test_index):
            folds.append(WalkForwardFold(year, train_index, test_index))
    return folds


def paired_daily_effect(
    frame: pd.DataFrame,
    *,
    group: str,
    outcome: str,
    date_column: str = "signal_date",
    high_label: str = "high",
    low_label: str = "low",
) -> pd.Series:
    required = {date_column, group, outcome}
    if not required.issubset(frame.columns):
        raise ValueError(f"missing paired columns: {sorted(required - set(frame.columns))}")
    selected = frame.loc[:, [date_column, group, outcome]].copy()
    selected[date_column] = pd.to_datetime(selected[date_column])
    selected[outcome] = pd.to_numeric(selected[outcome], errors="coerce")
    daily = selected.groupby([date_column, group], observed=True)[outcome].mean().unstack(group)
    if high_label not in daily or low_label not in daily:
        return pd.Series(dtype=float, name="high_minus_low")
    result = (daily[high_label] - daily[low_label]).dropna()
    result.name = "high_minus_low"
    return result


def summarize_signal_group(
    frame: pd.DataFrame,
    outcome: str,
    *,
    date_column: str = "signal_date",
) -> dict[str, float | int | None]:
    if outcome not in frame or date_column not in frame:
        raise ValueError("summary requires outcome and signal date")
    values = pd.to_numeric(frame[outcome], errors="coerce").replace(
        [np.inf, -np.inf], np.nan
    ).dropna()
    gains = float(values[values > 0].sum())
    losses = float(-values[values < 0].sum())
    return {
        "observations": int(len(values)),
        "dates": int(pd.to_datetime(frame.loc[values.index, date_column]).nunique()),
        "average": float(values.mean()) if len(values) else None,
        "median": float(values.median()) if len(values) else None,
        "win_rate": float(values.gt(0).mean()) if len(values) else None,
        "profit_factor": gains / losses if losses > 0 else (np.inf if gains > 0 else None),
        "q01": float(values.quantile(.01)) if len(values) else None,
        "q05": float(values.quantile(.05)) if len(values) else None,
        "q95": float(values.quantile(.95)) if len(values) else None,
        "q99": float(values.quantile(.99)) if len(values) else None,
    }

