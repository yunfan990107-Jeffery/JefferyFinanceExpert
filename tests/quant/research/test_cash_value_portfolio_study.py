from __future__ import annotations

from datetime import date

import pandas as pd

from core.quant.data.repository import QuantRepository
from core.quant.research.cash_value_portfolio_study import build_rebalance_candidates


def test_rebalance_candidates_require_point_in_time_positive_cash(tmp_path) -> None:
    database = tmp_path / "quant.duckdb"
    repository = QuantRepository(database)
    repository.initialize()
    day = date(2026, 1, 6)
    codes = ["600000.SH", "600001.SH"]
    repository.upsert_frame(
        "raw_daily_valuation",
        pd.DataFrame([
            {"ts_code": code, "trade_date": day, "pb": value}
            for code, value in zip(codes, [1.0, 0.5])
        ]),
    )
    repository.upsert_frame(
        "raw_fina_indicator",
        pd.DataFrame([
            {
                "ts_code": code, "ann_date": date(2026, 1, 5),
                "end_date": date(2025, 12, 31), "update_flag": "0",
                "q_ocf_to_sales": cash,
            }
            for code, cash in zip(codes, [0.1, -0.1])
        ]),
    )
    repository.close()
    cache = tmp_path / "d6"
    cache.mkdir()
    pd.DataFrame({
        "ts_code": codes, "trade_date": pd.to_datetime([day, day]),
        "industry": ["same", "same"], "slot_return": [2.0, 3.0],
        "market_excess": [1.0, 2.0],
    }).to_parquet(cache / "panel-2026.parquet", index=False)

    result = build_rebalance_candidates(database, cache, [pd.Timestamp(day)])

    assert result.ts_code.tolist() == ["600000.SH"]
    assert result.factor_value.tolist() == [1.0]
    assert result.factor_score.tolist() == [0.0]
