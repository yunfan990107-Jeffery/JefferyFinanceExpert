import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from core.quant.research.attribution_study import label_code_signature
from core.quant.research.context_factor_catalog import FACTORS
from core.quant.research.context_factor_study import load_d0_inputs, run_analysis, validate_outputs


def test_loader_rejects_unfinished_or_changed_d0_manifest(tmp_path):
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps({"status": "running"}), encoding="utf-8")
    with pytest.raises(ValueError, match="complete"):
        load_d0_inputs(path)
    path.write_text(json.dumps({
        "status": "complete", "label_code_signature": "changed",
        "cache": str(tmp_path), "cache_batches": 0,
    }), encoding="utf-8")
    with pytest.raises(ValueError, match="dependencies changed"):
        load_d0_inputs(path)


def test_loader_requires_all_declared_cache_batches(tmp_path):
    cache = tmp_path / "cache"
    cache.mkdir()
    pd.DataFrame({"x": [1]}).to_parquet(cache / "batch-00000.parquet")
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps({
        "status": "complete", "label_code_signature": label_code_signature(),
        "cache": str(cache), "cache_batches": 2,
    }), encoding="utf-8")
    with pytest.raises(ValueError, match="batch count"):
        load_d0_inputs(path)


def _panels():
    dates = pd.to_datetime(
        list(pd.bdate_range("2019-01-02", periods=10))
        + list(pd.bdate_range("2021-01-04", periods=10))
        + list(pd.bdate_range("2024-01-02", periods=10))
    )
    periods = ["discovery"] * 10 + ["validation"] * 10 + ["retrospective_test"] * 10
    market = pd.DataFrame({
        "signal_date": dates, "period": periods,
        "mean_net": np.tile(np.arange(10), 3),
        "stress_mean": np.tile(np.arange(10), 3),
    })
    industry_rows = []
    for date, period in zip(dates, periods):
        for value in range(5):
            industry_rows.append({
                "signal_date": date, "period": period, "industry": f"I{value}",
                "mean_net": float(value), "stress_mean": float(value),
                "attempts": value + 1,
            })
    industry = pd.DataFrame(industry_rows)
    double5 = pd.DataFrame({
        "signal_date": dates, "period": periods,
        "complete": np.tile(np.arange(10), 3), "stress": np.tile(np.arange(10), 3),
    })
    for factor in FACTORS:
        target = market if factor.factor_id.startswith("M") else industry
        if target is market:
            target[factor.source_column] = np.tile(np.arange(10), 3)
            double5[factor.source_column] = np.tile(np.arange(10), 3)
        else:
            target[factor.source_column] = np.tile(np.arange(5), len(dates))
            double5[factor.source_column] = np.tile(np.arange(10), 3)
    calendars = {
        period: pd.DatetimeIndex(dates[np.asarray(periods) == period])
        for period in set(periods)
    }
    return market, industry, double5, calendars


def test_small_panels_produce_the_complete_report_contract(tmp_path):
    market, industry, double5, calendars = _panels()
    result = run_analysis(
        market, industry, double5, calendars=calendars,
        output=tmp_path, samples=30, seed=7,
    )
    cards = pd.read_csv(tmp_path / "factor_cards.csv")
    comparisons = pd.read_csv(tmp_path / "comparisons.csv")
    assert set(cards.factor_id) == {factor.factor_id for factor in FACTORS}
    assert len(pd.read_csv(tmp_path / "boundaries.csv")) == 12
    assert len(comparisons.query(
        "period == 'validation' and requested_block_length == 20 and outcome == 'mean_net'"
    )) == 12
    assert set(result) >= {"factor_cards", "comparisons", "boundaries"}
    assert (tmp_path / "double5_quintiles.csv").exists()
    primary = comparisons.query(
        "period == 'validation' and requested_block_length == 20 and outcome == 'mean_net'"
    )
    assert primary.observed_dates.gt(0).all()
    assert validate_outputs(result)["passed"]


def test_output_audit_rejects_a_primary_factor_without_observations(tmp_path):
    market, industry, double5, calendars = _panels()
    result = run_analysis(
        market, industry, double5, calendars=calendars,
        output=tmp_path, samples=30, seed=7,
    )
    primary = (
        result["comparisons"].period.eq("validation")
        & result["comparisons"].outcome.eq("mean_net")
        & result["comparisons"].requested_block_length.eq(20)
    )
    result["comparisons"].loc[primary.idxmax(), "observed_dates"] = 0
    audit = validate_outputs(result)
    assert not audit["passed"]
    assert audit["primary_factors_with_observations"] == 11
