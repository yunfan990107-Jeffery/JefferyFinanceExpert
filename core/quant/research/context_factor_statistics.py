"""Pure statistics for frozen D2 context-factor research."""
from __future__ import annotations

from collections.abc import Sequence

import numpy as np
import pandas as pd

from core.quant.research.calendar_statistics import (
    calendar_bootstrap,
    calendar_group_difference,
    holm_adjust,
)
from core.quant.research.context_factor_catalog import FACTORS


def fit_frozen_quintiles(values: pd.Series) -> tuple[float, float, float, float]:
    finite = _finite(values)
    if len(finite) < 5:
        raise ValueError("at least five finite discovery observations are required")
    result = tuple(float(value) for value in finite.quantile([.2, .4, .6, .8]).to_numpy())
    _validate_boundaries(result)
    return result  # type: ignore[return-value]


def assign_frozen_groups(values: pd.Series, boundaries: Sequence[float]) -> pd.Series:
    validated = _validate_boundaries(boundaries)
    numeric = pd.to_numeric(values, errors="coerce")
    result = pd.Series(pd.NA, index=values.index, dtype="Int64")
    array = numeric.to_numpy(dtype=float, na_value=np.nan)
    finite = np.isfinite(array)
    if finite.any():
        assigned = (
            np.searchsorted(np.asarray(validated), array[finite], side="left") + 1
        ).astype("int64")
        assigned[array[finite] <= validated[0]] = 1
        assigned[array[finite] >= validated[-1]] = 5
        result.loc[finite] = assigned
    return result


def daily_extreme_contrast(
    panel: pd.DataFrame,
    *,
    value: str,
    date_column: str = "signal_date",
    group_column: str = "quintile",
) -> pd.Series:
    required = {date_column, group_column, value}
    missing = required.difference(panel.columns)
    if missing:
        raise ValueError(f"missing contrast columns: {sorted(missing)}")
    frame = panel.loc[:, [date_column, group_column, value]].copy()
    frame[date_column] = pd.to_datetime(frame[date_column])
    frame[value] = pd.to_numeric(frame[value], errors="coerce")
    daily = frame.groupby([date_column, group_column], sort=True)[value].mean().unstack(group_column)
    if 1 not in daily or 5 not in daily:
        return pd.Series(dtype=float, name="q5_minus_q1")
    result = (daily[5] - daily[1]).dropna()
    result.name = "q5_minus_q1"
    return result


def summarize_groups(
    panel: pd.DataFrame,
    *,
    value: str,
    period_column: str = "period",
    date_column: str = "signal_date",
    group_column: str = "quintile",
) -> pd.DataFrame:
    required = {period_column, date_column, group_column, value}
    missing = required.difference(panel.columns)
    if missing:
        raise ValueError(f"missing summary columns: {sorted(missing)}")
    frame = panel.copy()
    frame[value] = pd.to_numeric(frame[value], errors="coerce")
    return (
        frame.dropna(subset=[value, group_column])
        .groupby([period_column, group_column], sort=True)
        .agg(
            observations=(value, "size"),
            dates=(date_column, "nunique"),
            average=(value, "mean"),
            median=(value, "median"),
            win_rate=(value, lambda series: float(series.gt(0).mean())),
        )
        .reset_index()
    )


def classify_factor(periods: pd.DataFrame) -> str:
    required = {"period", "estimate", "lower", "p_holm", "positive_year_share"}
    if not required.issubset(periods.columns):
        raise ValueError(f"missing classification columns: {sorted(required - set(periods.columns))}")
    expected = {"discovery", "validation", "retrospective_test"}
    if set(periods.period) != expected:
        return "watch"
    estimates = pd.to_numeric(periods.estimate, errors="coerce")
    if estimates.isna().any():
        return "watch"
    if estimates.lt(0).any():
        return "rejected"
    validation = periods.loc[periods.period.eq("validation")].iloc[0]
    selected = (
        float(validation.estimate) >= .20
        and pd.notna(validation.lower) and float(validation.lower) > 0
        and pd.notna(validation.p_holm) and float(validation.p_holm) < .05
        and pd.notna(validation.positive_year_share)
        and float(validation.positive_year_share) >= .60
    )
    return "selected" if selected else "watch"


def evaluate_factor(
    panel: pd.DataFrame,
    *,
    factor_id: str,
    source_column: str,
    calendars: dict[str, pd.DatetimeIndex],
    comparison_mode: str = "within_date",
    samples: int = 1000,
    seed: int = 7,
) -> dict[str, object]:
    if comparison_mode not in {"within_date", "across_dates"}:
        raise ValueError("comparison_mode must be within_date or across_dates")
    required = {"signal_date", "period", source_column, "mean_net", "stress_mean"}
    missing = required.difference(panel.columns)
    if missing:
        raise ValueError(f"missing evaluation columns: {sorted(missing)}")
    frame = panel.copy()
    frame["signal_date"] = pd.to_datetime(frame.signal_date)
    boundaries = fit_frozen_quintiles(
        frame.loc[frame.period.eq("discovery"), source_column]
    )
    frame["quintile"] = assign_frozen_groups(frame[source_column], boundaries)
    group_rows, comparison_rows, yearly_rows = [], [], []
    for outcome in ("mean_net", "stress_mean"):
        summary = summarize_groups(frame, value=outcome)
        summary.insert(0, "factor_id", factor_id)
        summary["outcome"] = outcome
        group_rows.append(summary)
        for period, calendar in calendars.items():
            selected = frame.loc[frame.period.eq(period)]
            if comparison_mode == "across_dates":
                dated = selected.set_index("signal_date")
                values = pd.to_numeric(dated[outcome], errors="coerce")
                groups = dated["quintile"]
                yearly_values = []
                for year, year_frame in selected.groupby(selected.signal_date.dt.year):
                    low = pd.to_numeric(
                        year_frame.loc[year_frame.quintile.eq(1), outcome], errors="coerce"
                    ).dropna()
                    high = pd.to_numeric(
                        year_frame.loc[year_frame.quintile.eq(5), outcome], errors="coerce"
                    ).dropna()
                    if len(low) and len(high):
                        yearly_values.append((int(year), float(high.mean() - low.mean())))
                yearly = pd.Series(dict(yearly_values), dtype=float)
            else:
                daily = daily_extreme_contrast(selected, value=outcome)
                yearly = daily.groupby(daily.index.year).mean() if not daily.empty else pd.Series(dtype=float)
            positive_year_share = float(yearly.gt(0).mean()) if len(yearly) else np.nan
            for year, estimate in yearly.items():
                yearly_rows.append({
                    "factor_id": factor_id, "period": period, "outcome": outcome,
                    "year": int(year), "estimate": float(estimate),
                })
            for block_length in (20, 40):
                if comparison_mode == "across_dates":
                    result = calendar_group_difference(
                        values, groups, calendar, samples=samples, seed=seed,
                        block_length=block_length,
                    )
                else:
                    result = calendar_bootstrap(
                        daily, calendar, samples=samples, seed=seed,
                        block_length=block_length,
                    )
                    result["comparison_mode"] = "within_date"
                    result["low_group"] = 1
                    result["high_group"] = 5
                    result["low_dates"] = result["observed_dates"]
                    result["high_dates"] = result["observed_dates"]
                comparison_rows.append({
                    "factor_id": factor_id, "period": period, "outcome": outcome,
                    "positive_year_share": positive_year_share, **result,
                })
    return {
        "boundaries": boundaries,
        "assigned": frame,
        "groups": pd.concat(group_rows, ignore_index=True),
        "comparisons": pd.DataFrame(comparison_rows),
        "yearly": pd.DataFrame(yearly_rows),
    }


def apply_validation_holm(comparisons: pd.DataFrame) -> pd.DataFrame:
    required = {"factor_id", "period", "outcome", "block_length", "p_centered"}
    missing = required.difference(comparisons.columns)
    if missing:
        raise ValueError(f"missing Holm columns: {sorted(missing)}")
    result = comparisons.copy()
    primary = (
        result.period.eq("validation")
        & result.outcome.eq("mean_net")
        & result.requested_block_length.eq(20)
    )
    family = result.loc[primary]
    expected = {factor.factor_id for factor in FACTORS}
    if len(family) != 12 or set(family.factor_id) != expected or family.factor_id.duplicated().any():
        raise ValueError("validation Holm correction requires the complete 12-factor family")
    result["p_holm"] = np.nan
    result.loc[primary, "p_holm"] = holm_adjust(family.p_centered.tolist())
    return result


def _finite(values: pd.Series) -> pd.Series:
    numeric = pd.to_numeric(values, errors="coerce").replace([np.inf, -np.inf], np.nan)
    return numeric.dropna()


def _validate_boundaries(values: Sequence[float]) -> tuple[float, float, float, float]:
    if len(values) != 4:
        raise ValueError("exactly four boundaries are required")
    try:
        result = tuple(float(value) for value in values)
    except (TypeError, ValueError) as exc:
        raise ValueError("boundaries must be numeric") from exc
    if not all(np.isfinite(result)):
        raise ValueError("boundaries must be finite")
    if any(left > right for left, right in zip(result, result[1:])):
        raise ValueError("boundaries must be monotonic")
    return result  # type: ignore[return-value]
