from __future__ import annotations

from datetime import date

import pandas as pd

from core.quant.data.repository import QuantRepository
from core.quant.research.financial_factor_study import (
    build_financial_year_panel,
    enforce_preregistered_directions,
)


def test_financial_filing_only_becomes_available_after_announcement_day(tmp_path) -> None:
    database = tmp_path / "quant.duckdb"
    repository = QuantRepository(database)
    repository.initialize()
    repository.upsert_frame(
        "raw_fina_indicator",
        pd.DataFrame(
            [{
                "ts_code": "600000.SH",
                "ann_date": date(2026, 1, 6),
                "end_date": date(2025, 12, 31),
                "update_flag": "0",
                "roe_yearly": 12.0,
                "q_roe": 3.0,
                "q_dt_roe": 2.8,
                "grossprofit_margin": 30.0,
                "q_gsprofit_margin": 29.0,
                "debt_to_assets": 45.0,
                "ocf_to_or": 0.2,
                "q_ocf_to_sales": 0.18,
                "q_sales_yoy": 8.0,
                "q_netprofit_yoy": 10.0,
                "dt_netprofit_yoy": 9.0,
            }]
        ),
    )
    repository.close()
    panel_path = tmp_path / "panel-2026.parquet"
    dates = pd.to_datetime(["2026-01-06", "2026-01-07"])
    pd.DataFrame(
        {
            "ts_code": ["600000.SH", "600000.SH"],
            "trade_date": dates,
            "industry": ["bank", "bank"],
            "slot_return": [1.0, 1.0],
            "market_excess": [0.8, 0.8],
            "industry_excess": [0.6, 0.6],
            "strict_excess": [0.4, 0.4],
        }
    ).to_parquet(panel_path, index=False)

    result = build_financial_year_panel(database, panel_path, 2026)

    assert pd.isna(result.loc[0, "roe_yearly"])
    assert result.loc[1, "roe_yearly"] == 12.0
    assert result.loc[1, "financial_age_days"] == 1


def test_financial_direction_is_frozen_before_discovery() -> None:
    cards = pd.DataFrame(
        {
            "factor_id": ["roe_yearly", "debt_to_assets"],
            "direction": [-1, -1],
            "all_discovery_gates": [True, True],
            "all_confirmation_gates": [True, True],
            "classification": ["confirmed", "confirmed"],
        }
    )

    result = enforce_preregistered_directions(cards).set_index("factor_id")

    assert result.loc["roe_yearly", "classification"] == "direction_rejected"
    assert result.loc["debt_to_assets", "classification"] == "confirmed"
