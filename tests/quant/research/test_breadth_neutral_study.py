import numpy as np
import pandas as pd
import duckdb

from core.quant.research.breadth_neutral_catalog import CANDIDATE_IDS
from core.quant.research.breadth_neutral_study import (
    build_predictions,
    build_year_panel,
    run_analysis,
)
from core.quant.research.signal_quality_catalog import FEATURES


def _events() -> pd.DataFrame:
    rows = []
    for year in range(2018, 2024):
        for day in range(12):
            date = pd.Timestamp(year, 1, 2) + pd.Timedelta(days=day)
            breadth = 0.1 + day * 0.07
            for stock in range(6):
                heat = stock / 5
                row = {
                    "signal_date": date,
                    "exit_date": date + pd.Timedelta(days=30),
                    "ts_code": f"{stock:06d}.SZ",
                    "period": "test",
                    "status": "closed",
                    "entered": True,
                    "net_return_pct": 2.0 + heat,
                    "matched_excess": 1.0 - heat,
                    "advancer_ratio": breadth,
                    "industry": f"I{stock % 2}",
                    "total_mv": 100 + stock,
                    "liquidity": 1 + heat,
                }
                for feature in FEATURES:
                    row[feature.feature_id] = heat + day / 100
                rows.append(row)
    return pd.DataFrame(rows)


def test_predictions_have_two_candidates_complete_years_and_unique_keys():
    predictions, coefficients = build_predictions(_events(), first_test_year=2021)
    assert set(predictions.candidate_id) == set(CANDIDATE_IDS)
    assert set(predictions.test_year) == {2021, 2022, 2023}
    assert not predictions[["candidate_id", "signal_date", "ts_code"]].duplicated().any()
    years = predictions.groupby("candidate_id").test_year.unique().map(set)
    assert all(value == {2021, 2022, 2023} for value in years)
    assert len(coefficients) == 3 * len(FEATURES)


def test_ridge_predictions_are_subset_of_breadth_gate_events():
    predictions, _ = build_predictions(_events(), first_test_year=2021)
    gate = predictions.loc[
        predictions.candidate_id.eq("breadth_gate"), ["signal_date", "ts_code"]
    ]
    ridge = predictions.loc[
        predictions.candidate_id.eq("breadth_neutral_ridge"), ["signal_date", "ts_code"]
    ]
    merged = ridge.merge(gate, on=["signal_date", "ts_code"], how="left", indicator=True)
    assert merged._merge.eq("both").all()


def test_cross_year_unfinished_labels_cannot_change_next_year_predictions():
    frame = _events()
    first, _ = build_predictions(frame, first_test_year=2021)
    changed = frame.copy()
    crossing = (
        changed.signal_date.dt.year.eq(2022)
        & changed.exit_date.ge("2023-01-01")
    )
    # Create an explicit boundary case whose outcome is unavailable at 2023-01-01.
    boundary = changed.signal_date.dt.year.eq(2022) & changed.signal_date.dt.day.eq(13)
    changed.loc[boundary, "exit_date"] = pd.Timestamp("2023-01-15")
    original = changed.copy()
    second, _ = build_predictions(original, first_test_year=2021)
    changed.loc[boundary | crossing, "matched_excess"] += 999
    third, _ = build_predictions(changed, first_test_year=2021)
    key = "candidate_id == 'breadth_neutral_ridge' and test_year == 2023"
    np.testing.assert_allclose(
        second.query(key).candidate_score.to_numpy(),
        third.query(key).candidate_score.to_numpy(),
    )
    assert len(first.query(key)) == len(second.query(key))


def test_training_and_label_boundaries_precede_test_year():
    predictions, _ = build_predictions(_events(), first_test_year=2021)
    assert (
        pd.to_datetime(predictions.train_end).dt.year < predictions.test_year
    ).all()
    assert (
        pd.to_datetime(predictions.train_label_end).dt.year < predictions.test_year
    ).all()


def test_run_analysis_emits_both_primary_modes_and_passes_audit(tmp_path):
    frame = _events()
    calendar = pd.date_range("2021-01-01", "2023-12-31", freq="B")
    result = run_analysis(
        frame,
        calendar=calendar,
        output=tmp_path,
        samples=50,
        seed=7,
        first_test_year=2021,
    )
    comparisons = result["comparisons"]
    assert {
        ("breadth_gate", "matched_universe"),
        ("breadth_neutral_ridge", "within_gate"),
        ("breadth_neutral_ridge", "matched_universe"),
    }.issubset(set(zip(comparisons.candidate_id, comparisons.comparison_mode)))
    assert set(result["cards"].candidate_id) == set(CANDIDATE_IDS)
    assert result["audit"]["passed"]
    assert not (tmp_path / "predictions.csv").exists()
    assert (tmp_path / "comparisons.csv").exists()
    assert (tmp_path / "audit.json").exists()


def test_build_year_panel_uses_full_universe_non_signal_controls(tmp_path):
    date = pd.Timestamp("2022-01-04")
    codes = ["target", "same", "other_signal", "industry", "size", "liq", "same2"]
    labels = pd.DataFrame({
        "signal_date": [date] * 7,
        "exit_date": [date + pd.Timedelta(days=30)] * 7,
        "ts_code": codes,
        "period": ["test"] * 7,
        "status": ["closed"] * 7,
        "entered": [True] * 7,
        "net_return_pct": [5.0, 1.0, 99.0, 99.0, 99.0, 99.0, 3.0],
        "industry": ["I1", "I1", "I1", "I2", "I1", "I1", "I1"],
        "liquidity": [2, 2, 2, 2, 2, 100, 2],
        "B": [True, False, True, False, False, False, False],
    })
    label_path = tmp_path / "labels.parquet"
    labels.to_parquet(label_path, index=False)
    features = labels.loc[labels.ts_code.eq("target"), [
        "signal_date", "exit_date", "ts_code", "period", "status", "entered",
        "net_return_pct", "industry", "liquidity",
    ]].copy()
    features["total_mv"] = 2.0
    for feature in FEATURES:
        features[feature.feature_id] = 0.1
    feature_path = tmp_path / "features.parquet"
    features.to_parquet(feature_path, index=False)
    d2_path = tmp_path / "d2.parquet"
    pd.DataFrame({
        "signal_date": [date], "ts_code": ["target"], "advancer_ratio": [0.8],
        "above_ma60_ratio": [0.5],
    }).to_parquet(d2_path, index=False)
    connection = duckdb.connect()
    connection.execute("CREATE SCHEMA q")
    connection.execute("CREATE TABLE q.raw_daily_basic(ts_code VARCHAR, trade_date DATE, total_mv DOUBLE)")
    connection.executemany(
        "INSERT INTO q.raw_daily_basic VALUES (?, ?, ?)",
        [(code, date.date(), value) for code, value in zip(codes, [2, 2, 2, 2, 100, 2, 2])],
    )
    result = build_year_panel(
        connection,
        label_path=label_path,
        feature_path=feature_path,
        d2_path=d2_path,
        year=2022,
    )
    connection.close()
    assert len(result) == 1
    assert result.matched_control_count.iloc[0] == 2
    assert result.matched_control_mean.iloc[0] == 2.0
    assert result.matched_excess.iloc[0] == 3.0
    assert result.advancer_ratio.iloc[0] == 0.8
