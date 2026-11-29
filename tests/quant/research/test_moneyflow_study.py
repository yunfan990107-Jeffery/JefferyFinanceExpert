from __future__ import annotations

import pandas as pd
import pytest

from core.quant.data.repository import QuantRepository

from core.quant.research.moneyflow_study import (
    build_moneyflow_year_panel,
    enforce_preregistered_directions,
)


def test_preregistered_direction_cannot_flip_after_seeing_discovery() -> None:
    cards = pd.DataFrame(
        {
            "factor_id": ["large_imbalance_1", "small_imbalance_5"],
            "direction": [-1, -1],
            "all_discovery_gates": [True, True],
            "all_confirmation_gates": [True, True],
            "classification": ["confirmed", "confirmed"],
        }
    )

    result = enforce_preregistered_directions(cards)

    indexed = result.set_index("factor_id")
    assert indexed.loc["large_imbalance_1", "classification"] == "direction_rejected"
    assert indexed.loc["small_imbalance_5", "classification"] == "confirmed"
    assert indexed.loc["large_imbalance_1", "all_discovery_gates"] == False


def test_year_panel_reuses_d6_labels_and_adds_point_in_time_flow(tmp_path) -> None:
    database = tmp_path / "quant.duckdb"
    repository = QuantRepository(database)
    repository.initialize()
    dates = pd.bdate_range("2026-01-05", periods=5)
    rows = []
    for when in dates:
        row = {"ts_code": "600000.SH", "trade_date": when.date()}
        for size in ("sm", "md", "lg", "elg"):
            row[f"buy_{size}_vol"] = 1.0
            row[f"sell_{size}_vol"] = 1.0
            row[f"buy_{size}_amount"] = 30.0 if size in ("lg", "elg") else 20.0
            row[f"sell_{size}_amount"] = 20.0
        row["net_mf_vol"] = 0.0
        row["net_mf_amount"] = 0.0
        rows.append(row)
    repository.upsert_frame("raw_moneyflow", pd.DataFrame(rows))
    repository.close()
    panel_path = tmp_path / "panel-2026.parquet"
    pd.DataFrame(
        {
            "ts_code": ["600000.SH"],
            "trade_date": [dates[-1]],
            "industry": ["bank"],
            "slot_return": [1.0],
            "market_excess": [0.8],
            "industry_excess": [0.6],
            "strict_excess": [0.4],
        }
    ).to_parquet(panel_path, index=False)

    result = build_moneyflow_year_panel(database, panel_path, 2026)

    assert len(result) == 1
    assert result.large_imbalance_5.iloc[0] == pytest.approx(20 / 180)
    assert result.large_persistence_5.iloc[0] == pytest.approx(1.0)
