"""Moving-block inference on the full exchange calendar, including empty days."""
from __future__ import annotations

import numpy as np
import pandas as pd


def calendar_bootstrap(values: pd.Series, calendar, *, weights: pd.Series | None = None,
                       samples: int = 1000, seed: int = 7, block_length: int = 20) -> dict:
    dates = pd.DatetimeIndex(calendar)
    if dates.empty or dates.has_duplicates or not dates.is_monotonic_increasing:
        raise ValueError('calendar must be nonempty, unique and increasing')
    if samples < 1 or block_length < 1 or values.index.has_duplicates:
        raise ValueError('invalid bootstrap arguments')
    data = values.reindex(dates).to_numpy(dtype=float)
    weight = (weights.reindex(dates).to_numpy(dtype=float) if weights is not None
              else np.ones(len(dates)))
    valid = np.isfinite(data) & np.isfinite(weight) & (weight > 0)
    numerator = np.where(valid, data * weight, 0.)
    denominator = np.where(valid, weight, 0.)
    estimate = float(numerator.sum() / denominator.sum()) if valid.any() else None
    result = dict(estimate=estimate, lower=None, upper=None, p_centered=None,
                  calendar_dates=len(dates), observed_dates=int(valid.sum()),
                  requested_block_length=block_length,
                  block_length=min(block_length, len(dates)), samples=samples,
                  valid_draws=0, seed=seed, status='insufficient_data',
                  weighting='event' if weights is not None else 'date')
    if valid.sum() < 2:
        return result
    rng = np.random.default_rng(seed)
    length = result['block_length']
    draws = []
    for _ in range(samples):
        starts = rng.integers(0, len(dates) - length + 1, size=int(np.ceil(len(dates) / length)))
        indices = (starts[:, None] + np.arange(length)).ravel()[:len(dates)]
        mass = denominator[indices].sum()
        if mass > 0:
            draws.append(numerator[indices].sum() / mass)
    result['valid_draws'] = len(draws)
    if len(draws) < 2:
        return result
    draws = np.asarray(draws)
    result.update(lower=float(np.quantile(draws, .025)), upper=float(np.quantile(draws, .975)),
                  p_centered=float((1 + (np.abs(draws - estimate) >= abs(estimate)).sum()) / (1 + len(draws))),
                  status='ok' if len(draws) >= .9 * samples and valid.sum() >= 20 else 'sparse')
    return result


def calendar_group_difference(
    values: pd.Series,
    groups: pd.Series,
    calendar,
    *,
    low_group: int = 1,
    high_group: int = 5,
    samples: int = 1000,
    seed: int = 7,
    block_length: int = 20,
) -> dict:
    """Compare high- and low-group date means with full-calendar block resampling."""
    dates = pd.DatetimeIndex(calendar)
    if dates.empty or dates.has_duplicates or not dates.is_monotonic_increasing:
        raise ValueError("calendar must be nonempty, unique and increasing")
    if samples < 1 or block_length < 1 or values.index.has_duplicates or groups.index.has_duplicates:
        raise ValueError("invalid bootstrap arguments")
    data = values.reindex(dates).to_numpy(dtype=float)
    labels = pd.to_numeric(groups.reindex(dates), errors="coerce").to_numpy(dtype=float)
    finite = np.isfinite(data) & np.isfinite(labels)
    low = finite & (labels == low_group)
    high = finite & (labels == high_group)
    low_dates, high_dates = int(low.sum()), int(high.sum())
    estimate = float(data[high].mean() - data[low].mean()) if low.any() and high.any() else None
    effective_length = min(block_length, len(dates))
    result = dict(
        estimate=estimate, lower=None, upper=None, p_centered=None,
        calendar_dates=len(dates), observed_dates=low_dates + high_dates,
        low_dates=low_dates, high_dates=high_dates,
        low_group=low_group, high_group=high_group,
        requested_block_length=block_length, block_length=effective_length,
        samples=samples, valid_draws=0, seed=seed, status="insufficient_data",
        weighting="date", comparison_mode="across_dates",
    )
    if low_dates < 2 or high_dates < 2:
        return result
    rng = np.random.default_rng(seed)
    draws = []
    for _ in range(samples):
        starts = rng.integers(
            0, len(dates) - effective_length + 1,
            size=int(np.ceil(len(dates) / effective_length)),
        )
        indices = (starts[:, None] + np.arange(effective_length)).ravel()[:len(dates)]
        sampled_low = low[indices]
        sampled_high = high[indices]
        if sampled_low.any() and sampled_high.any():
            sampled = data[indices]
            draws.append(sampled[sampled_high].mean() - sampled[sampled_low].mean())
    result["valid_draws"] = len(draws)
    if len(draws) < 2:
        return result
    draws = np.asarray(draws)
    result.update(
        lower=float(np.quantile(draws, .025)),
        upper=float(np.quantile(draws, .975)),
        p_centered=float((1 + (np.abs(draws - estimate) >= abs(estimate)).sum()) / (1 + len(draws))),
        status="ok" if len(draws) >= .9 * samples and min(low_dates, high_dates) >= 20 else "sparse",
    )
    return result


def holm_adjust(values) -> list[float]:
    """Missing tests remain in the declared family, treated as p=1 for ordering."""
    original = np.asarray(values, dtype=float)
    finite = np.isfinite(original)
    order = np.argsort(np.where(finite, original, 1.))
    adjusted = np.empty(len(original))
    maximum = 0.
    for rank, i in enumerate(order):
        maximum = max(maximum, min(1., (len(original) - rank) * (original[i] if finite[i] else 1.)))
        adjusted[i] = maximum if finite[i] else np.nan
    return adjusted.tolist()
