from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from core.quant.research.factor_census_catalog import CensusFactor
from core.quant.research.factor_census_study import (
    apply_discovery_fdr,
    build_candidate_cards,
    factor_target,
    year_factor_metrics,
)


def test_industry_factors_use_market_excess_while_stock_factors_use_industry_excess() -> None:
    stock = CensusFactor("stock", "stock", "test")
    industry = CensusFactor("industry_factor", "industry_factor", "test", kind="industry")

    assert factor_target(stock) == ("industry_excess", ("industry",))
    assert factor_target(industry) == ("market_excess", ())


def test_year_metrics_keep_each_date_as_one_observation() -> None:
    dates = pd.to_datetime(["2026-01-05", "2026-01-06"])
    rows = []
    for when in dates:
        for industry in ("A", "B"):
            for value in range(1, 11):
                rows.append(
                    {
                        "trade_date": when,
                        "industry": industry,
                        "stock_factor": float(value),
                        "industry_factor": 1.0 if industry == "A" else 2.0,
                        "slot_return": float(value),
                        "market_excess": float(value),
                        "industry_excess": float(value),
                        "strict_excess": float(value),
                    }
                )
    panel = pd.DataFrame(rows)
    factors = (
        CensusFactor("stock_factor", "stock_factor", "test"),
        CensusFactor("industry_factor", "industry_factor", "test", kind="industry"),
    )

    daily, coverage = year_factor_metrics(panel, factors=factors)

    stock_spread = daily.loc[
        daily.factor_id.eq("stock_factor") & daily.metric.eq("main_spread"), "value"
    ]
    assert stock_spread.tolist() == pytest.approx([8.0, 8.0])
    assert coverage.set_index("factor_id").loc["stock_factor", "coverage"] == 1.0
    assert set(daily.loc[daily.factor_id.eq("industry_factor"), "target"]) == {"market_excess"}


def test_discovery_fdr_adjusts_only_eligible_primary_family() -> None:
    cards = pd.DataFrame(
        {
            "factor_id": ["a", "b", "c"],
            "eligible_for_test": [True, True, False],
            "p_value": [0.01, 0.04, 0.001],
        }
    )

    result = apply_discovery_fdr(cards)

    assert result.set_index("factor_id").loc["a", "q_value"] == pytest.approx(0.02)
    assert result.set_index("factor_id").loc["b", "q_value"] == pytest.approx(0.04)
    assert np.isnan(result.set_index("factor_id").loc["c", "q_value"])


def test_candidate_cards_require_discovery_and_frozen_confirmation_gates() -> None:
    factors = (
        CensusFactor("strong", "strong", "test"),
        CensusFactor("weak", "weak", "test"),
    )
    dates = []
    for year in range(2016, 2027):
        dates.extend(pd.bdate_range(f"{year}-01-04", periods=10))
    rows = []
    for factor in factors:
        for when in dates:
            strong = factor.factor_id == "strong"
            main = 1.0 if strong else (1.0 if when.year <= 2020 else -1.0)
            for metric, value in (
                ("main_spread", main),
                ("strict_spread", 0.5 if strong else -0.5),
                ("rank_ic", 0.1 if strong else 0.0),
            ):
                rows.append(
                    {
                        "factor_id": factor.factor_id,
                        "kind": factor.kind,
                        "trade_date": when,
                        "metric": metric,
                        "value": value,
                        "target": "industry_excess",
                    }
                )
    coverage = pd.DataFrame(
        [
            {
                "factor_id": factor.factor_id,
                "kind": factor.kind,
                "year": year,
                "observations": 2000,
                "total_rows": 2000,
                "coverage": 1.0,
                "dates": 10,
                "minimum_coverage": factor.minimum_coverage,
            }
            for factor in factors
            for year in range(2016, 2027)
        ]
    )

    cards, _ = build_candidate_cards(
        pd.DataFrame(rows),
        coverage,
        calendar=pd.DatetimeIndex(dates),
        factors=factors,
        samples=200,
        seed=7,
    )

    indexed = cards.set_index("factor_id")
    assert indexed.loc["strong", "classification"] == "confirmed"
    assert bool(indexed.loc["strong", "all_confirmation_gates"])
    assert indexed.loc["weak", "classification"] != "confirmed"
