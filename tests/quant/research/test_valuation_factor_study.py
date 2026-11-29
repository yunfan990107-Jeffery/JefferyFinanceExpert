from __future__ import annotations

from datetime import date

import pandas as pd

from core.quant.data.repository import QuantRepository
from core.quant.research.valuation_factor_study import (
    build_valuation_year_panel,
    enforce_preregistered_directions,
)


def test_valuation_panel_uses_same_day_close_values_and_positive_multiples(tmp_path) -> None:
    database = tmp_path / "quant.duckdb"
    repository = QuantRepository(database)
    repository.initialize()
    repository.upsert_frame(
        "raw_daily_valuation",
        pd.DataFrame(
            [
                {
                    "ts_code": "600000.SH", "trade_date": date(2026, 1, 6),
                    "pe_ttm": 10.0, "pb": 2.0, "ps_ttm": 4.0, "dv_ttm": 3.0,
                },
                {
                    "ts_code": "000001.SZ", "trade_date": date(2026, 1, 6),
                    "pe_ttm": -10.0, "pb": 0.0, "ps_ttm": -2.0, "dv_ttm": None,
                },
            ]
        ),
    )
    repository.close()
    path = tmp_path / "panel-2026.parquet"
    pd.DataFrame(
        {
            "ts_code": ["600000.SH", "000001.SZ"],
            "trade_date": pd.to_datetime(["2026-01-06", "2026-01-06"]),
            "industry": ["bank", "bank"],
            "slot_return": [1.0, 1.0],
            "market_excess": [0.8, 0.8],
            "industry_excess": [0.6, 0.6],
            "strict_excess": [0.4, 0.4],
        }
    ).to_parquet(path, index=False)

    result = build_valuation_year_panel(database, path, 2026).set_index("ts_code")

    assert result.loc["600000.SH", "earnings_yield"] == 0.1
    assert result.loc["600000.SH", "book_yield"] == 0.5
    assert result.loc["600000.SH", "sales_yield"] == 0.25
    assert result.loc["600000.SH", "dividend_yield"] == 3.0
    assert pd.isna(result.loc["000001.SZ", "earnings_yield"])
    assert pd.isna(result.loc["000001.SZ", "book_yield"])
    assert pd.isna(result.loc["000001.SZ", "sales_yield"])


def test_all_valuation_directions_are_frozen_high() -> None:
    cards = pd.DataFrame(
        {
            "factor_id": ["earnings_yield", "book_yield"],
            "direction": [-1, 1],
            "all_discovery_gates": [True, True],
            "all_confirmation_gates": [True, True],
            "classification": ["confirmed", "confirmed"],
        }
    )

    result = enforce_preregistered_directions(cards).set_index("factor_id")

    assert result.loc["earnings_yield", "classification"] == "direction_rejected"
    assert result.loc["book_yield", "classification"] == "confirmed"
