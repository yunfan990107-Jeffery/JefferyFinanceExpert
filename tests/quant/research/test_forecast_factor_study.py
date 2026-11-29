from __future__ import annotations

from datetime import date

import pandas as pd

from core.quant.data.repository import QuantRepository
from core.quant.research.forecast_factor_study import (
    build_forecast_year_panel,
    enforce_preregistered_directions,
)


def test_forecast_is_available_only_on_first_trade_date_after_announcement(tmp_path) -> None:
    database = tmp_path / "quant.duckdb"
    repository = QuantRepository(database)
    repository.initialize()
    repository.upsert_frame(
        "raw_forecast",
        pd.DataFrame(
            [
                {"ts_code": "600000.SH", "ann_date": date(2026, 1, 5), "end_date": date(2025, 12, 31), "forecast_type": "略增", "p_change_min": 10.0, "p_change_max": 20.0, "net_profit_min": 1.0, "net_profit_max": 2.0, "last_parent_net": 1.0, "first_ann_date": date(2026, 1, 5)},
                {"ts_code": "600000.SH", "ann_date": date(2026, 1, 6), "end_date": date(2025, 12, 31), "forecast_type": "预增", "p_change_min": 30.0, "p_change_max": 50.0, "net_profit_min": 2.0, "net_profit_max": 3.0, "last_parent_net": 1.0, "first_ann_date": date(2026, 1, 5)},
            ]
        ),
    )
    repository.close()
    path = tmp_path / "panel-2026.parquet"
    pd.DataFrame(
        {
            "ts_code": ["600000.SH"] * 3,
            "trade_date": pd.to_datetime(["2026-01-05", "2026-01-06", "2026-01-07"]),
            "industry": ["bank"] * 3,
            "slot_return": [1.0] * 3,
            "market_excess": [0.8] * 3,
            "industry_excess": [0.6] * 3,
            "strict_excess": [0.4] * 3,
        }
    ).to_parquet(path, index=False)

    result = build_forecast_year_panel(database, path, 2026)

    assert result.trade_date.tolist() == [pd.Timestamp("2026-01-06"), pd.Timestamp("2026-01-07")]
    assert result.forecast_midpoint.tolist() == [15.0, 40.0]
    assert pd.isna(result.forecast_revision.iloc[0])
    assert result.forecast_revision.iloc[1] == 25.0


def test_forecast_directions_are_frozen_high() -> None:
    cards = pd.DataFrame(
        {
            "factor_id": ["forecast_midpoint", "forecast_revision"],
            "direction": [-1, 1],
            "all_discovery_gates": [True, True],
            "all_confirmation_gates": [True, True],
            "classification": ["confirmed", "confirmed"],
        }
    )
    result = enforce_preregistered_directions(cards).set_index("factor_id")
    assert result.loc["forecast_midpoint", "classification"] == "direction_rejected"
    assert result.loc["forecast_revision", "classification"] == "confirmed"
