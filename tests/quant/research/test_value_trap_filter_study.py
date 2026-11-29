from __future__ import annotations

from datetime import date

import pandas as pd

from core.quant.data.repository import QuantRepository
from core.quant.research.value_trap_filter_study import (
    build_value_trap_year_panel,
    enforce_preregistered_directions,
)


def test_value_trap_panel_uses_same_day_pb_and_strictly_prior_financials(tmp_path) -> None:
    database = tmp_path / "quant.duckdb"
    repository = QuantRepository(database)
    repository.initialize()
    repository.upsert_frame(
        "raw_daily_valuation",
        pd.DataFrame(
            [
                {
                    "ts_code": "600000.SH", "trade_date": date(2026, 1, 6),
                    "pb": 2.0,
                },
                {
                    "ts_code": "600000.SH", "trade_date": date(2026, 1, 7),
                    "pb": 4.0,
                },
            ]
        ),
    )
    repository.upsert_frame(
        "raw_fina_indicator",
        pd.DataFrame(
            [
                {
                    "ts_code": "600000.SH", "ann_date": date(2026, 1, 6),
                    "end_date": date(2025, 9, 30), "update_flag": "0",
                    "q_dt_roe": -2.0, "q_ocf_to_sales": -0.1,
                    "q_netprofit_yoy": -8.0,
                },
                {
                    "ts_code": "600000.SH", "ann_date": date(2026, 1, 6),
                    "end_date": date(2025, 12, 31), "update_flag": "0",
                    "q_dt_roe": 2.0, "q_ocf_to_sales": 0.1,
                    "q_netprofit_yoy": 8.0,
                },
            ]
        ),
    )
    repository.close()
    panel_path = tmp_path / "panel-2026.parquet"
    pd.DataFrame(
        {
            "ts_code": ["600000.SH", "600000.SH"],
            "trade_date": pd.to_datetime(["2026-01-06", "2026-01-07"]),
            "industry": ["bank", "bank"],
            "slot_return": [1.0, 1.0], "market_excess": [0.8, 0.8],
            "industry_excess": [0.6, 0.6], "strict_excess": [0.4, 0.4],
        }
    ).to_parquet(panel_path, index=False)

    result = build_value_trap_year_panel(database, panel_path, 2026)

    assert pd.isna(result.loc[0, "book_positive_profit"])
    assert result.loc[1, "book_positive_profit"] == 0.25
    assert result.loc[1, "book_positive_cash"] == 0.25
    assert result.loc[1, "book_positive_growth"] == 0.25
    assert result.loc[1, "book_quality_all"] == 0.25
    assert result.loc[1, "financial_age_days"] == 1


def test_value_trap_filters_mask_nonpositive_or_stale_quality(tmp_path) -> None:
    database = tmp_path / "quant.duckdb"
    repository = QuantRepository(database)
    repository.initialize()
    repository.upsert_frame(
        "raw_daily_valuation",
        pd.DataFrame(
            [{"ts_code": "000001.SZ", "trade_date": date(2026, 1, 7), "pb": 1.0}]
        ),
    )
    repository.upsert_frame(
        "raw_fina_indicator",
        pd.DataFrame(
            [{
                "ts_code": "000001.SZ", "ann_date": date(2024, 1, 1),
                "end_date": date(2023, 12, 31), "update_flag": "0",
                "q_dt_roe": 1.0, "q_ocf_to_sales": -0.1,
                "q_netprofit_yoy": 2.0,
            }]
        ),
    )
    repository.close()
    panel_path = tmp_path / "panel-2026.parquet"
    pd.DataFrame(
        {
            "ts_code": ["000001.SZ"],
            "trade_date": pd.to_datetime(["2026-01-07"]),
            "industry": ["bank"], "slot_return": [1.0],
            "market_excess": [0.8], "industry_excess": [0.6],
            "strict_excess": [0.4],
        }
    ).to_parquet(panel_path, index=False)

    result = build_value_trap_year_panel(database, panel_path, 2026).iloc[0]

    assert result["financial_age_days"] > 550
    assert pd.isna(result["book_positive_profit"])
    assert pd.isna(result["book_positive_cash"])
    assert pd.isna(result["book_positive_growth"])
    assert pd.isna(result["book_quality_all"])


def test_all_value_trap_directions_are_frozen_high() -> None:
    cards = pd.DataFrame(
        {
            "factor_id": ["book_positive_profit", "book_quality_all"],
            "direction": [-1, 1],
            "all_discovery_gates": [True, True],
            "all_confirmation_gates": [True, True],
            "classification": ["confirmed", "confirmed"],
        }
    )

    result = enforce_preregistered_directions(cards).set_index("factor_id")

    assert result.loc["book_positive_profit", "classification"] == "direction_rejected"
    assert result.loc["book_quality_all", "classification"] == "confirmed"
