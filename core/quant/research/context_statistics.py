"""Context-feature binning statistics and date-block bootstrap utilities."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

import numpy as np
import pandas as pd

from core.quant.errors import QuantError


MIN_BIN_OBSERVATIONS = 20
QUINTILE_LABELS = ("Q1", "Q2", "Q3", "Q4", "Q5")


@dataclass(frozen=True)
class MonotonicityResult:
    direction: str
    violation_count: int
    valid_count: int


@dataclass(frozen=True)
class BootstrapResult:
    sample_unit: str
    samples: int
    seed: int
    requested_block_length: int
    block_length: int
    observation_count: int
    status: str
    estimate: float | None
    lower_bound: float | None
    upper_bound: float | None


def fit_quintile_boundaries(values: pd.Series) -> tuple[float, float, float, float]:
    """Fit 20/40/60/80 percentile boundaries from finite training values."""
    finite_values = _finite_numeric_series(values)
    if len(finite_values) < 5:
        raise QuantError("at least 5 finite training values are required")

    quantiles = finite_values.quantile([0.2, 0.4, 0.6, 0.8], interpolation="linear")
    boundaries = tuple(float(value) for value in quantiles.to_numpy())
    if len(boundaries) != 4 or not all(np.isfinite(boundaries)):
        raise QuantError("quintile boundaries must be finite")
    return boundaries  # type: ignore[return-value]


def assign_quintiles(values: pd.Series, boundaries: Sequence[float]) -> pd.Series:
    """Assign finite values into frozen quintile boundaries as nullable Int64."""
    validated = _validate_boundaries(boundaries)
    numeric = pd.to_numeric(values, errors="coerce")
    result = pd.Series(pd.NA, index=values.index, dtype="Int64")
    finite_mask = np.isfinite(numeric.to_numpy(dtype=float, na_value=np.nan))
    if finite_mask.any():
        finite_values = numeric[finite_mask].to_numpy(dtype=float)
        assigned = np.searchsorted(np.asarray(validated, dtype=float), finite_values, side="right") + 1
        assigned[finite_values >= validated[-1]] = 5
        assigned[finite_values <= validated[0]] = 1
        result.loc[finite_mask] = assigned.astype("int64")
    return result


def monotonicity_summary(values: pd.Series) -> MonotonicityResult:
    """Summarize adjacent monotonic violations in original valid-value order."""
    valid = _finite_numeric_series(values)
    valid_count = int(len(valid))
    if valid_count < 2:
        return MonotonicityResult("none", 0, valid_count)

    items = valid.to_numpy(dtype=float)
    first = items[0]
    last = items[-1]
    if last > first:
        direction = "increasing"
        violation_count = int(np.sum(np.diff(items) < 0))
    elif last < first:
        direction = "decreasing"
        violation_count = int(np.sum(np.diff(items) > 0))
    else:
        direction = "flat"
        violation_count = int(np.sum(np.diff(items) != 0))
    return MonotonicityResult(direction, violation_count, valid_count)


def summarize_context_bins(events: pd.DataFrame, feature: str) -> pd.DataFrame:
    """Build fixed Q1-Q5 context bin statistics for a caller-provided sample."""
    required = {feature, "return_pct", "signal_date"}
    missing = required.difference(events.columns)
    if missing:
        raise QuantError(f"missing required columns: {sorted(missing)}")

    boundaries = fit_quintile_boundaries(events[feature])
    quintiles = assign_quintiles(events[feature], boundaries)
    rows = []
    for quintile in range(1, 6):
        bin_events = events.loc[quintiles == quintile]
        returns = _finite_numeric_series(bin_events["return_pct"])
        observation_count = int(len(bin_events))
        signal_date_count = int(bin_events["signal_date"].nunique(dropna=True))
        row = {
            "quintile": f"Q{quintile}",
            "lower_bound": _lower_bound_for_quintile(quintile, boundaries),
            "upper_bound": _upper_bound_for_quintile(quintile, boundaries),
            "observation_count": observation_count,
            "signal_date_count": signal_date_count,
            "average_return_pct": _mean_or_nan(returns),
            "median_return_pct": _median_or_nan(returns),
            "average_excess_return_pct": _optional_column_mean(bin_events, "excess_return_pct"),
            "win_rate": _win_rate(returns),
            "average_win_pct": _mean_or_nan(returns[returns > 0]),
            "average_loss_pct": _mean_or_nan(returns[returns < 0]),
            "profit_factor": _profit_factor(returns),
            "average_mfe_pct": _optional_column_mean(bin_events, "mfe_pct"),
            "average_mae_pct": _optional_column_mean(bin_events, "mae_pct"),
            "status": "ok" if observation_count >= MIN_BIN_OBSERVATIONS else "insufficient_data",
        }
        rows.append(row)

    summary = pd.DataFrame(rows)
    monotonic = monotonicity_summary(summary["average_return_pct"])
    summary["monotonic_direction"] = monotonic.direction
    summary["monotonic_violation_count"] = monotonic.violation_count
    return summary


def date_block_bootstrap(
    events: pd.DataFrame,
    value: str,
    *,
    block_length: int,
    samples: int,
    seed: int,
) -> BootstrapResult:
    """Estimate a 95% CI from moving blocks over signal-date aggregated means."""
    if "signal_date" not in events.columns or value not in events.columns:
        raise QuantError("events must contain signal_date and value columns")
    if block_length <= 0:
        raise QuantError("block_length must be positive")
    if samples <= 0:
        raise QuantError("samples must be positive")

    daily = (
        events.assign(_value=pd.to_numeric(events[value], errors="coerce"))
        .replace([np.inf, -np.inf], np.nan)
        .dropna(subset=["signal_date", "_value"])
        .groupby("signal_date", sort=True)["_value"]
        .mean()
        .sort_index()
    )
    observation_count = int(len(daily))
    effective_block_length = min(block_length, observation_count)
    if observation_count < 2:
        return BootstrapResult(
            sample_unit="signal_date",
            samples=samples,
            seed=seed,
            requested_block_length=block_length,
            block_length=effective_block_length,
            observation_count=observation_count,
            status="insufficient_data",
            estimate=None,
            lower_bound=None,
            upper_bound=None,
        )

    data = daily.to_numpy(dtype=float)
    rng = np.random.default_rng(seed)
    estimates = np.empty(samples, dtype=float)
    start_high = observation_count - effective_block_length + 1
    for sample_index in range(samples):
        pieces: list[np.ndarray] = []
        sampled = 0
        while sampled < observation_count:
            start = int(rng.integers(0, start_high))
            block = data[start : start + effective_block_length]
            pieces.append(block)
            sampled += len(block)
        resampled = np.concatenate(pieces)[:observation_count]
        estimates[sample_index] = float(np.mean(resampled))

    lower_bound, upper_bound = np.percentile(estimates, [2.5, 97.5])
    return BootstrapResult(
        sample_unit="signal_date",
        samples=samples,
        seed=seed,
        requested_block_length=block_length,
        block_length=effective_block_length,
        observation_count=observation_count,
        status="ok",
        estimate=float(np.mean(data)),
        lower_bound=float(lower_bound),
        upper_bound=float(upper_bound),
    )


def date_block_bootstrap_difference(
    events: pd.DataFrame,
    value: str,
    *,
    group: str,
    high: object,
    low: object,
    block_length: int,
    samples: int,
    seed: int,
) -> BootstrapResult:
    """Estimate a high-minus-low mean difference using signal-date blocks."""
    required = {"signal_date", value, group}
    if not required.issubset(events.columns):
        raise QuantError(f"events must contain {sorted(required)}")
    if block_length <= 0:
        raise QuantError("block_length must be positive")
    if samples <= 0:
        raise QuantError("samples must be positive")

    daily = (
        events.assign(_value=pd.to_numeric(events[value], errors="coerce"))
        .replace([np.inf, -np.inf], np.nan)
        .dropna(subset=["signal_date", "_value", group])
        .groupby(["signal_date", group], sort=True)["_value"]
        .mean()
        .unstack(group)
        .sort_index()
    )
    observation_count = int(len(daily))
    effective_block_length = min(block_length, observation_count)
    if (
        observation_count < 2
        or high not in daily.columns
        or low not in daily.columns
        or daily[high].notna().sum() < 2
        or daily[low].notna().sum() < 2
    ):
        return BootstrapResult(
            sample_unit="signal_date",
            samples=samples,
            seed=seed,
            requested_block_length=block_length,
            block_length=effective_block_length,
            observation_count=observation_count,
            status="insufficient_data",
            estimate=None,
            lower_bound=None,
            upper_bound=None,
        )

    high_values = daily[high].to_numpy(dtype=float)
    low_values = daily[low].to_numpy(dtype=float)
    estimate = float(np.nanmean(high_values) - np.nanmean(low_values))
    rng = np.random.default_rng(seed)
    estimates = np.empty(samples, dtype=float)
    start_high = observation_count - effective_block_length + 1
    for sample_index in range(samples):
        pieces: list[np.ndarray] = []
        sampled = 0
        while sampled < observation_count:
            start = int(rng.integers(0, start_high))
            block = np.arange(start, start + effective_block_length)
            pieces.append(block)
            sampled += len(block)
        indices = np.concatenate(pieces)[:observation_count]
        sampled_high = high_values[indices]
        sampled_low = low_values[indices]
        if not np.isfinite(sampled_high).any() or not np.isfinite(sampled_low).any():
            estimates[sample_index] = np.nan
            continue
        estimates[sample_index] = float(
            np.nanmean(sampled_high) - np.nanmean(sampled_low)
        )
    finite = estimates[np.isfinite(estimates)]
    if len(finite) < 2:
        return BootstrapResult(
            sample_unit="signal_date",
            samples=samples,
            seed=seed,
            requested_block_length=block_length,
            block_length=effective_block_length,
            observation_count=observation_count,
            status="insufficient_data",
            estimate=estimate,
            lower_bound=None,
            upper_bound=None,
        )
    lower_bound, upper_bound = np.percentile(finite, [2.5, 97.5])
    return BootstrapResult(
        sample_unit="signal_date",
        samples=samples,
        seed=seed,
        requested_block_length=block_length,
        block_length=effective_block_length,
        observation_count=observation_count,
        status="ok",
        estimate=estimate,
        lower_bound=float(lower_bound),
        upper_bound=float(upper_bound),
    )


def _finite_numeric_series(values: pd.Series) -> pd.Series:
    numeric = pd.to_numeric(values, errors="coerce")
    finite_mask = np.isfinite(numeric.to_numpy(dtype=float, na_value=np.nan))
    return numeric.loc[finite_mask]


def _validate_boundaries(boundaries: Sequence[float]) -> tuple[float, float, float, float]:
    if len(boundaries) != 4:
        raise QuantError("exactly 4 quintile boundaries are required")
    try:
        validated = tuple(float(value) for value in boundaries)
    except (TypeError, ValueError) as exc:
        raise QuantError("quintile boundaries must be numeric") from exc
    if not all(np.isfinite(validated)):
        raise QuantError("quintile boundaries must be finite")
    if any(left > right for left, right in zip(validated, validated[1:])):
        raise QuantError("quintile boundaries must be monotonic non-decreasing")
    return validated  # type: ignore[return-value]


def _lower_bound_for_quintile(quintile: int, boundaries: Sequence[float]) -> float | None:
    return None if quintile == 1 else float(boundaries[quintile - 2])


def _upper_bound_for_quintile(quintile: int, boundaries: Sequence[float]) -> float | None:
    return None if quintile == 5 else float(boundaries[quintile - 1])


def _mean_or_nan(values: pd.Series) -> float:
    if len(values) == 0:
        return np.nan
    return float(values.mean())


def _median_or_nan(values: pd.Series) -> float:
    if len(values) == 0:
        return np.nan
    return float(values.median())


def _optional_column_mean(events: pd.DataFrame, column: str) -> float:
    if column not in events.columns:
        return np.nan
    return _mean_or_nan(_finite_numeric_series(events[column]))


def _win_rate(returns: pd.Series) -> float:
    if len(returns) == 0:
        return np.nan
    return float((returns > 0).mean())


def _profit_factor(returns: pd.Series) -> float:
    wins = returns[returns > 0].sum()
    losses = returns[returns < 0].sum()
    if losses == 0:
        return np.nan
    return float(wins / abs(losses))
