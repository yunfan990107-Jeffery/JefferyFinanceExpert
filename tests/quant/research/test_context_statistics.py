from __future__ import annotations

import warnings

import numpy as np
import pandas as pd
import pytest

from core.quant.errors import QuantError
from core.quant.research.context_statistics import (
    MIN_BIN_OBSERVATIONS,
    assign_quintiles,
    date_block_bootstrap,
    date_block_bootstrap_difference,
    fit_quintile_boundaries,
    monotonicity_summary,
    summarize_context_bins,
)


def test_quintile_boundaries_are_fit_once_and_can_score_later_samples() -> None:
    boundaries = fit_quintile_boundaries(pd.Series(range(100)))

    assert boundaries == pytest.approx((19.8, 39.6, 59.4, 79.2))
    scored = assign_quintiles(pd.Series([5, 95]), boundaries)
    assert str(scored.dtype) == "Int64"
    assert scored.tolist() == [1, 5]


def test_quintile_assignment_keeps_non_finite_values_missing_with_repeated_boundaries() -> None:
    scored = assign_quintiles(
        pd.Series([0.0, 1.0, 2.0, np.nan, np.inf, -np.inf]),
        (1.0, 1.0, 1.0, 1.0),
    )

    assert scored.tolist()[:3] == [1, 1, 5]
    assert scored.isna().tolist()[3:] == [True, True, True]


def test_quintile_validation_rejects_bad_training_values_and_boundaries() -> None:
    with pytest.raises(QuantError):
        fit_quintile_boundaries(pd.Series([1.0, 2.0, np.nan, np.inf]))

    with pytest.raises(QuantError):
        assign_quintiles(pd.Series([1.0]), (1.0, 3.0, 2.0, 4.0))

    with pytest.raises(QuantError):
        assign_quintiles(pd.Series([1.0]), (1.0, 2.0, 3.0))


def test_monotonicity_reports_direction_and_adjacent_violations() -> None:
    result = monotonicity_summary(pd.Series([1, 2, 3, 2, 5]))

    assert result.direction == "increasing"
    assert result.violation_count == 1
    assert result.valid_count == 5


def test_monotonicity_uses_valid_index_order_and_does_not_invent_short_trends() -> None:
    short = monotonicity_summary(pd.Series([np.nan, 3.0]))
    flat = monotonicity_summary(pd.Series([2.0, np.nan, 2.0, 2.0]))

    assert short.direction == "none"
    assert short.violation_count == 0
    assert short.valid_count == 1
    assert flat.direction == "flat"
    assert flat.violation_count == 0


def test_summarize_context_bins_keeps_empty_bins_and_computes_hand_checked_stats() -> None:
    events = pd.DataFrame(
        {
            "signal_date": [
                "2026-01-01",
                "2026-01-01",
                "2026-01-02",
                "2026-01-03",
                "2026-01-04",
                "2026-01-05",
                "2026-01-06",
                "2026-01-07",
                "2026-01-08",
                "2026-01-09",
            ],
            "context_feature": [0, 0, 0, 0, 0, 100, 100, 100, 100, 100],
            "return_pct": [10.0, -5.0, 15.0, -10.0, 20.0, 1.0, -1.0, 2.0, -2.0, 3.0],
            "excess_return_pct": [9.0, -6.0, 14.0, -11.0, 19.0, 0.5, -1.5, 1.5, -2.5, 2.5],
            "mfe_pct": [12.0, 1.0, 18.0, 2.0, 22.0, 2.0, 0.5, 3.0, 0.25, 4.0],
            "mae_pct": [-1.0, -6.0, -2.0, -11.0, -3.0, -0.5, -2.0, -0.25, -3.0, -0.1],
        }
    )

    summary = summarize_context_bins(events, "context_feature")

    assert summary["quintile"].tolist() == ["Q1", "Q2", "Q3", "Q4", "Q5"]
    q1 = summary.loc[summary["quintile"] == "Q1"].iloc[0]
    assert q1["observation_count"] == 5
    assert q1["signal_date_count"] == 4
    assert q1["average_return_pct"] == pytest.approx(6.0)
    assert q1["median_return_pct"] == pytest.approx(10.0)
    assert q1["average_excess_return_pct"] == pytest.approx(5.0)
    assert q1["win_rate"] == pytest.approx(0.6)
    assert q1["average_win_pct"] == pytest.approx(15.0)
    assert q1["average_loss_pct"] == pytest.approx(-7.5)
    assert q1["profit_factor"] == pytest.approx(45.0 / 15.0)
    assert q1["average_mfe_pct"] == pytest.approx(11.0)
    assert q1["average_mae_pct"] == pytest.approx(-4.6)
    assert q1["status"] == "insufficient_data"

    q3 = summary.loc[summary["quintile"] == "Q3"].iloc[0]
    assert q3["observation_count"] == 0
    assert q3["signal_date_count"] == 0
    assert pd.isna(q3["average_return_pct"])
    assert pd.isna(q3["profit_factor"])
    assert q3["status"] == "insufficient_data"

    assert set(summary["monotonic_direction"]) == {"decreasing"}
    assert set(summary["monotonic_violation_count"]) == {0}
    assert MIN_BIN_OBSERVATIONS >= 20


def test_summarize_context_bins_rejects_missing_required_columns() -> None:
    with pytest.raises(QuantError):
        summarize_context_bins(pd.DataFrame({"signal_date": ["2026-01-01"], "return_pct": [1.0]}), "missing")


def test_date_block_bootstrap_aggregates_by_signal_date_before_resampling() -> None:
    events = pd.DataFrame(
        {
            "signal_date": [
                "2026-01-01",
                "2026-01-01",
                "2026-01-02",
                "2026-01-02",
                "2026-01-03",
                "2026-01-03",
            ],
            "return_pct": [1000.0, -1000.0, 10.0, 10.0, 20.0, 20.0],
        }
    )

    first = date_block_bootstrap(events, "return_pct", block_length=2, samples=200, seed=7)
    second = date_block_bootstrap(events, "return_pct", block_length=2, samples=200, seed=7)

    assert first == second
    assert first.sample_unit == "signal_date"
    assert first.samples == 200
    assert first.seed == 7
    assert first.block_length == 2
    assert first.observation_count == 3
    assert first.status == "ok"
    assert first.estimate == pytest.approx(10.0)
    assert first.lower_bound is not None
    assert first.upper_bound is not None
    assert abs(first.estimate) < 50.0


def test_date_block_bootstrap_validates_parameters_and_reports_insufficient_data() -> None:
    events = pd.DataFrame({"signal_date": ["2026-01-01"], "return_pct": [5.0]})

    with pytest.raises(QuantError):
        date_block_bootstrap(events, "return_pct", block_length=0, samples=10, seed=1)

    with pytest.raises(QuantError):
        date_block_bootstrap(events, "missing", block_length=1, samples=10, seed=1)

    result = date_block_bootstrap(events, "return_pct", block_length=5, samples=10, seed=1)
    assert result.status == "insufficient_data"
    assert result.observation_count == 1
    assert result.estimate is None
    assert result.lower_bound is None
    assert result.upper_bound is None


def test_date_block_bootstrap_reports_requested_and_effective_block_lengths() -> None:
    events = pd.DataFrame(
        {
            "signal_date": ["2026-01-01", "2026-01-02", "2026-01-03"],
            "return_pct": [1.0, 2.0, 3.0],
        }
    )

    result = date_block_bootstrap(
        events, "return_pct", block_length=20, samples=10, seed=7
    )

    assert result.requested_block_length == 20
    assert result.block_length == 3


def test_date_block_bootstrap_difference_estimates_daily_q5_minus_q1() -> None:
    events = pd.DataFrame(
        {
            "signal_date": [
                "2026-01-01",
                "2026-01-01",
                "2026-01-01",
                "2026-01-02",
                "2026-01-02",
                "2026-01-02",
            ],
            "quintile": ["Q1", "Q1", "Q5", "Q1", "Q5", "Q5"],
            "return_pct": [1.0, 3.0, 5.0, 2.0, 6.0, 8.0],
        }
    )

    result = date_block_bootstrap_difference(
        events,
        "return_pct",
        group="quintile",
        high="Q5",
        low="Q1",
        block_length=2,
        samples=100,
        seed=7,
    )

    # Daily Q5 means are 5 and 7; daily Q1 means are 2 and 2.
    assert result.estimate == pytest.approx(4.0)
    assert result.sample_unit == "signal_date"
    assert result.observation_count == 2


def test_date_block_bootstrap_difference_ignores_samples_missing_one_group() -> None:
    events = pd.DataFrame(
        {
            "signal_date": [
                "2026-01-01",
                "2026-01-02",
                "2026-01-02",
                "2026-01-03",
            ],
            "quintile": ["Q1", "Q1", "Q5", "Q5"],
            "return_pct": [1.0, 2.0, 5.0, 7.0],
        }
    )

    with warnings.catch_warnings(record=True) as captured:
        warnings.simplefilter("always")
        result = date_block_bootstrap_difference(
            events,
            "return_pct",
            group="quintile",
            high="Q5",
            low="Q1",
            block_length=1,
            samples=100,
            seed=7,
        )

    assert not [warning for warning in captured if warning.category is RuntimeWarning]
    assert result.status == "ok"
    assert result.estimate == pytest.approx(4.5)
