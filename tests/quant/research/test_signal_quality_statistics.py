import numpy as np
import pandas as pd
import pytest

from core.quant.research.signal_quality_statistics import (
    assign_frozen_tail,
    expanding_year_folds,
    paired_daily_effect,
    score_low_heat,
    summarize_signal_group,
)


def _score_frame():
    rows = []
    for date in pd.to_datetime(["2020-01-02", "2020-01-03"]):
        for name, value in (("coolest", 1.0), ("middle", 2.0), ("hottest", 3.0)):
            rows.append({
                "signal_date": date, "ts_code": name,
                "distance_ma60": value, "turnover_rate_f": value,
                "volatility20": value, "range_pct": value,
                "daily_return_pct": value,
            })
    return pd.DataFrame(rows)


def test_low_heat_score_is_equal_weight_contemporaneous_rank():
    frame = _score_frame()
    result = score_low_heat(frame)
    assert result.iloc[0] == pytest.approx(1.0)
    assert result.iloc[2] == pytest.approx(1 / 3)


def test_future_dates_do_not_change_past_scores_and_four_members_are_required():
    frame = _score_frame()
    before = score_low_heat(frame)
    future = frame.iloc[:3].copy()
    future["signal_date"] = pd.Timestamp("2030-01-02")
    after = score_low_heat(pd.concat([frame, future], ignore_index=True)).iloc[:len(frame)]
    np.testing.assert_allclose(before, after)
    broken = frame.copy()
    broken.loc[0, ["distance_ma60", "turnover_rate_f"]] = np.nan
    assert pd.isna(score_low_heat(broken).iloc[0])


def test_frozen_tail_uses_training_boundaries_only():
    training = pd.Series(np.linspace(0, 1, 101))
    score = pd.Series([0.0, 0.5, 1.0])
    assigned = assign_frozen_tail(score, training)
    assert assigned.tolist() == ["low", "middle", "high"]
    changed_future = pd.concat([score, pd.Series([1e9])], ignore_index=True)
    assert assign_frozen_tail(score, training).equals(
        assign_frozen_tail(changed_future, training).iloc[:3].reset_index(drop=True)
    )


def test_expanding_folds_never_train_on_test_or_future_years():
    dates = pd.to_datetime(["2019-01-02", "2020-01-02", "2021-01-02", "2022-01-03"])
    frame = pd.DataFrame({"signal_date": dates})
    folds = expanding_year_folds(frame, first_test_year=2021)
    assert [fold.test_year for fold in folds] == [2021, 2022]
    assert frame.loc[folds[0].train_index, "signal_date"].dt.year.max() == 2020
    assert frame.loc[folds[0].test_index, "signal_date"].dt.year.unique().tolist() == [2021]


def test_paired_effect_requires_both_groups_on_the_same_date():
    frame = pd.DataFrame({
        "signal_date": pd.to_datetime(["2020-01-02"] * 3 + ["2020-01-03"]),
        "group": ["high", "high", "low", "high"],
        "net": [3.0, 5.0, 1.0, 9.0],
    })
    result = paired_daily_effect(frame, group="group", outcome="net")
    assert result.to_dict() == {pd.Timestamp("2020-01-02"): 3.0}


def test_group_summary_reports_tail_and_profit_factor():
    frame = pd.DataFrame({
        "signal_date": pd.to_datetime(["2020-01-02", "2020-01-03", "2020-01-06"]),
        "net": [-2.0, 1.0, 3.0],
    })
    result = summarize_signal_group(frame, "net")
    assert result["observations"] == 3
    assert result["dates"] == 3
    assert result["profit_factor"] == 2.0
    assert result["win_rate"] == pytest.approx(2 / 3)
