from datetime import date, timedelta

import numpy as np
import pandas as pd

from core.quant.research.signal_quality_catalog import FEATURES
from core.quant.research.strategy_one_d28_neutral_rank import (
    CANDIDATE_ID,
    build_neutral_predictions,
    prepare_model_training,
    style_neutral_target,
)


def test_style_neutral_target_removes_same_day_style_group_mean():
    frame = pd.DataFrame([
        {
            "signal_date": date(2020, 1, 2),
            "industry": industry,
            "total_mv": 100.0,
            "liquidity": 10.0,
            "complete": value,
        }
        for industry, values in (("A", (1.0, 2.0, 3.0)), ("B", (8.0, 10.0, 12.0)))
        for value in values
    ])

    residual = style_neutral_target(frame, target="complete", minimum_group=3)

    observed = frame.assign(residual=residual).groupby("industry").residual.mean()
    assert np.allclose(observed.to_numpy(), 0.0)
    assert residual.notna().all()


def test_style_neutral_target_falls_back_to_same_day_mean_for_small_group():
    frame = pd.DataFrame([
        {
            "signal_date": date(2020, 1, 2),
            "industry": industry,
            "total_mv": 100.0,
            "liquidity": 10.0,
            "complete": value,
        }
        for industry, value in (("A", 1.0), ("B", 3.0))
    ])

    residual = style_neutral_target(frame, target="complete", minimum_group=3)

    assert residual.tolist() == [-1.0, 1.0]


def test_prepare_model_training_purges_unavailable_labels_before_neutralising():
    test_start = pd.Timestamp("2021-01-01")
    frame = pd.DataFrame([
        {
            "signal_date": date(2020, 12, 1),
            "exit_date": exit_date,
            "industry": "A",
            "total_mv": 100.0,
            "liquidity": 10.0,
            "complete": value,
        }
        for exit_date, value in (
            (date(2020, 12, 20), 1.0),
            (date(2020, 12, 21), 3.0),
            (date(2021, 1, 4), 100.0),
        )
    ])

    observed = prepare_model_training(frame, test_start=test_start)

    assert observed.complete.tolist() == [1.0, 3.0]
    assert observed.neutral_complete.tolist() == [-1.0, 1.0]
    assert observed.exit_date.max() < test_start


def _walk_forward_panel() -> pd.DataFrame:
    rows = []
    for year in range(2018, 2023):
        for offset in range(40):
            signal = date(year, 3, 1) + timedelta(days=offset)
            row = {
                "signal_date": signal,
                "exit_date": signal + timedelta(days=20),
                "ts_code": f"{offset + 1:06d}.SZ",
                "period": "discovery",
                "status": "closed",
                "entered": True,
                "net_return_pct": float(offset - 2),
                "industry": "A" if offset < 20 else "B",
                "liquidity": 10.0 + offset,
                "volatility": 1.0,
                "total_mv": 100.0 + 10 * offset,
            }
            row.update({
                feature.feature_id: float(offset + feature_index / 100)
                for feature_index, feature in enumerate(FEATURES)
            })
            rows.append(row)
    return pd.DataFrame(rows)


def test_neutral_predictions_use_only_prior_year_labels():
    predictions, coefficients = build_neutral_predictions(_walk_forward_panel())

    assert set(predictions.candidate_id) == {CANDIDATE_ID}
    assert set(predictions.test_year) == {2021, 2022}
    assert not predictions[["candidate_id", "signal_date", "ts_code"]].duplicated().any()
    assert (
        pd.to_datetime(predictions.train_label_end).dt.year
        < predictions.test_year
    ).all()
    assert set(coefficients.test_year) == {2021, 2022}
