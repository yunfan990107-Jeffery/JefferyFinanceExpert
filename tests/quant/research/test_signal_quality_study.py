import numpy as np
import pandas as pd

from core.quant.research.signal_quality_catalog import CANDIDATE_IDS, FEATURES
from core.quant.research.signal_quality_study import (
    matched_high_deltas,
    random_same_day_baseline,
    run_analysis,
    validate_outputs,
)


def _events():
    rows = []
    for year in range(2019, 2023):
        for day, date in enumerate(pd.bdate_range(f"{year}-01-02", periods=25)):
            for stock in range(5):
                heat = float(stock + (day % 3) / 10)
                row = {
                    "signal_date": date, "ts_code": f"{stock:06d}.SZ",
                    "exit_date": date + pd.Timedelta(days=30),
                    "period": "discovery" if year <= 2020 else "validation",
                    "status": "closed", "entered": True,
                    "net_return_pct": 3.0 - heat + (day % 2) * .1,
                    "industry": f"I{stock % 2}", "liquidity": heat,
                    "volatility": heat, "total_mv": 100 + stock,
                }
                for feature in FEATURES:
                    row[feature.feature_id] = heat
                rows.append(row)
    return pd.DataFrame(rows)


def test_walk_forward_analysis_outputs_only_predictions_from_prior_years(tmp_path):
    frame = _events()
    calendar = pd.bdate_range("2021-01-01", "2022-12-31")
    result = run_analysis(frame, calendar=calendar, output=tmp_path, samples=30, seed=7)
    predictions = result["predictions"]
    assert set(predictions.candidate_id) == set(CANDIDATE_IDS)
    assert set(predictions.test_year) == {2021, 2022}
    assert (pd.to_datetime(predictions.train_end).dt.year < predictions.test_year).all()
    assert (pd.to_datetime(predictions.train_label_end).dt.year < predictions.test_year).all()
    assert not predictions[["candidate_id", "signal_date", "ts_code"]].duplicated().any()
    assert set(result["cards"].candidate_id) == set(CANDIDATE_IDS)
    assert result["audit"]["passed"]
    assert len(result["model_coefficients"]) == 2 * len(FEATURES)
    assert len(result["feature_coverage"]) == len(FEATURES)


def test_output_audit_rejects_duplicate_or_missing_candidate_year(tmp_path):
    frame = _events()
    calendar = pd.bdate_range("2021-01-01", "2022-12-31")
    result = run_analysis(frame, calendar=calendar, output=tmp_path, samples=20, seed=7)
    duplicate = result["predictions"].iloc[[0]]
    broken = dict(result)
    broken["predictions"] = pd.concat([result["predictions"], duplicate], ignore_index=True)
    assert not validate_outputs(broken)["passed"]
    broken = dict(result)
    broken["predictions"] = result["predictions"].loc[
        ~(
            result["predictions"].candidate_id.eq(CANDIDATE_IDS[0])
            & result["predictions"].test_year.eq(2022)
        )
    ]
    assert not validate_outputs(broken)["passed"]


def test_analysis_preserves_failed_entries_in_stress_outcome(tmp_path):
    frame = _events()
    frame.loc[frame.index[-1], ["status", "entered", "net_return_pct"]] = [
        "entry_limit_up", False, np.nan,
    ]
    calendar = pd.bdate_range("2021-01-01", "2022-12-31")
    result = run_analysis(frame, calendar=calendar, output=tmp_path, samples=20, seed=7)
    row = result["predictions"].loc[
        result["predictions"].ts_code.eq(frame.iloc[-1].ts_code)
        & result["predictions"].signal_date.eq(frame.iloc[-1].signal_date)
    ].iloc[0]
    assert pd.isna(row.complete)
    assert row.stress == 0.0


def test_cross_year_outcomes_cannot_change_next_year_model_predictions(tmp_path):
    frame = _events()
    crossing = frame.loc[
        frame.signal_date.dt.year.eq(2021)
    ].iloc[:5].copy()
    crossing["signal_date"] = pd.Timestamp("2021-12-20")
    crossing["exit_date"] = pd.Timestamp("2022-01-20")
    crossing["net_return_pct"] = [-50.0, -25.0, 0.0, 25.0, 50.0]
    frame = pd.concat([frame, crossing], ignore_index=True)
    calendar = pd.bdate_range("2021-01-01", "2022-12-31")
    first = run_analysis(frame, calendar=calendar, output=tmp_path / "first", samples=20, seed=7)
    frame.loc[frame.signal_date.eq(pd.Timestamp("2021-12-20")), "net_return_pct"] *= -100
    second = run_analysis(frame, calendar=calendar, output=tmp_path / "second", samples=20, seed=7)
    key = "candidate_id == 'ridge_return_rank' and test_year == 2022"
    left = first["predictions"].query(key).candidate_score.to_numpy()
    right = second["predictions"].query(key).candidate_score.to_numpy()
    np.testing.assert_allclose(left, right)


def test_matching_uses_same_date_industry_size_and_liquidity_strata():
    date = pd.Timestamp("2022-01-04")
    frame = pd.DataFrame({
        "candidate_id": "x", "test_year": 2022, "signal_date": date,
        "ts_code": ["a", "b", "c", "d"],
        "score_group": ["high", "middle", "middle", "middle"],
        "industry": ["I1", "I1", "I2", "I1"],
        "total_mv": [100, 100, 100, 1000],
        "liquidity": [1.0, 1.0, 1.0, 9.0],
        "complete": [5.0, 1.0, 99.0, 99.0],
        "stress": [5.0, 1.0, 99.0, 99.0],
    })
    result = matched_high_deltas(frame)
    assert len(result) == 2
    assert set(result.outcome) == {"complete", "stress"}
    assert result.matched_delta.tolist() == [4.0, 4.0]
    assert result.matched_control_count.tolist() == [1, 1]


def test_random_same_day_baseline_is_reproducible():
    frame = pd.DataFrame({
        "candidate_id": "x", "test_year": 2022,
        "signal_date": pd.to_datetime(["2022-01-04"] * 4),
        "score_group": ["high", "middle", "middle", "low"],
        "complete": [4.0, 1.0, 2.0, -1.0],
    })
    first = random_same_day_baseline(frame, repetitions=5, seed=7)
    second = random_same_day_baseline(frame, repetitions=5, seed=7)
    pd.testing.assert_frame_equal(first, second)
    assert len(first) == 5
