import numpy as np
import pandas as pd
import pytest

from core.quant.research.context_factor_statistics import (
    apply_validation_holm,
    assign_frozen_groups,
    classify_factor,
    daily_extreme_contrast,
    evaluate_factor,
    fit_frozen_quintiles,
    summarize_groups,
)


def test_boundaries_are_fit_only_from_discovery_values():
    discovery = pd.Series(range(1, 101), dtype=float)
    boundaries = fit_frozen_quintiles(discovery)
    assert boundaries == pytest.approx((20.8, 40.6, 60.4, 80.2))
    future = pd.Series([-1e9, 1e9])
    assert assign_frozen_groups(future, boundaries).tolist() == [1, 5]


def test_equal_values_are_never_randomly_split_and_missing_stays_missing():
    values = pd.Series([0.0, 1.0, 1.0, 2.0, np.nan])
    result = assign_frozen_groups(values, (1.0, 1.0, 1.5, 2.0))
    assert result.iloc[1] == result.iloc[2]
    assert pd.isna(result.iloc[-1])
    assert str(result.dtype) == "Int64"


def test_values_equal_to_outer_boundaries_remain_in_extreme_groups():
    values = pd.Series([0.0, 1.0, 2.0, 4.0])
    result = assign_frozen_groups(values, (0.0, 1.0, 2.0, 4.0))
    assert result.tolist() == [1, 2, 3, 5]


def test_invalid_training_and_boundaries_are_rejected():
    with pytest.raises(ValueError, match="five finite"):
        fit_frozen_quintiles(pd.Series([1, 2, np.nan]))
    with pytest.raises(ValueError, match="four"):
        assign_frozen_groups(pd.Series([1]), (1, 2, 3))
    with pytest.raises(ValueError, match="monotonic"):
        assign_frozen_groups(pd.Series([1]), (1, 3, 2, 4))


def test_industry_contrast_is_q5_minus_q1_within_each_date():
    dates = pd.to_datetime(["2020-01-02"] * 4 + ["2020-01-03"] * 3 + ["2020-01-06"])
    panel = pd.DataFrame({
        "signal_date": dates,
        "quintile": [1, 1, 5, 5, 1, 5, 5, 1],
        "mean_net": [0, 2, 4, 4, 3, 1, 3, 9],
    })
    daily = daily_extreme_contrast(panel, value="mean_net")
    assert daily.loc[pd.Timestamp("2020-01-02")] == 3
    assert daily.loc[pd.Timestamp("2020-01-03")] == -1
    assert pd.Timestamp("2020-01-06") not in daily.index
    assert daily.mean() == 1


def test_group_summary_reports_dates_and_observations_without_weighting_by_attempts():
    panel = pd.DataFrame({
        "period": ["discovery"] * 3,
        "signal_date": pd.to_datetime(["2020-01-02", "2020-01-02", "2020-01-03"]),
        "quintile": [1, 1, 1], "mean_net": [1, 3, 10], "attempts": [1, 99, 1],
    })
    row = summarize_groups(panel, value="mean_net").iloc[0]
    assert row.observations == 3
    assert row.dates == 2
    assert row.average == pytest.approx(14 / 3)


def _periods(**changes):
    frame = pd.DataFrame({
        "period": ["discovery", "validation", "retrospective_test"],
        "estimate": [.3, .25, .22], "lower": [.1, .05, .01],
        "upper": [.5, .45, .43], "p_holm": [.03, .03, .04],
        "positive_year_share": [.75, .75, .67],
    })
    for name, value in changes.items():
        frame.loc[frame.period.eq("validation"), name] = value
    return frame


def test_factor_passes_only_when_all_registered_gates_hold():
    assert classify_factor(_periods()) == "selected"
    assert classify_factor(_periods(p_holm=.06)) == "watch"
    frame = _periods()
    frame.loc[frame.period.eq("retrospective_test"), "estimate"] = -.01
    assert classify_factor(frame) == "rejected"


def test_evaluation_freezes_discovery_groups_and_uses_full_period_calendar():
    dates = pd.bdate_range("2020-01-01", periods=30)
    panel = pd.DataFrame({
        "signal_date": dates,
        "period": ["discovery"] * 10 + ["validation"] * 10 + ["retrospective_test"] * 10,
        "factor": list(range(10)) + [0, 9] * 5 + [0, 9] * 5,
        "mean_net": list(range(10)) * 3,
        "stress_mean": list(range(10)) * 3,
    })
    result = evaluate_factor(
        panel, factor_id="M1", source_column="factor",
        calendars={name: dates for name in panel.period.unique()}, samples=30, seed=7,
        comparison_mode="across_dates",
    )
    assert result["boundaries"] == pytest.approx((1.8, 3.6, 5.4, 7.2))
    validation = result["assigned"].query("period == 'validation'")
    assert set(validation.quintile) == {1, 5}
    assert set(result["comparisons"].requested_block_length) == {20, 40}
    validation_row = result["comparisons"].query(
        "period == 'validation' and outcome == 'mean_net' and requested_block_length == 20"
    ).iloc[0]
    assert validation_row.observed_dates == 10
    assert validation_row.comparison_mode == "across_dates"


def test_holm_requires_the_complete_twelve_factor_family():
    rows = pd.DataFrame({
        "factor_id": [f"M{i}" for i in range(1, 7)] + [f"I{i}" for i in range(1, 7)],
        "period": "validation", "outcome": "mean_net", "block_length": 20,
        "requested_block_length": 20,
        "p_centered": [.01] * 12,
    })
    result = apply_validation_holm(rows)
    assert result.p_holm.notna().sum() == 12
    assert result.p_holm.iloc[0] == pytest.approx(.12)
    with pytest.raises(ValueError, match="12-factor"):
        apply_validation_holm(rows.iloc[:-1])
