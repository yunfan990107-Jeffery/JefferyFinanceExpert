from __future__ import annotations

from datetime import date

import pandas as pd

from core.quant.data.repository import QuantRepository
from core.quant.research.cash_value_transfer_study import build_cash_value_events


def test_cash_value_score_uses_only_positive_cash_industry_universe(tmp_path) -> None:
    database = tmp_path / "quant.duckdb"
    repository = QuantRepository(database)
    repository.initialize()
    announcement = date(2026, 1, 5)
    signal_day = date(2026, 1, 6)
    codes = [f"60000{i}.SH" for i in range(6)]
    repository.upsert_frame(
        "raw_daily_valuation",
        pd.DataFrame([
            {"ts_code": code, "trade_date": signal_day, "pb": pb}
            for code, pb in zip(codes, [5.0, 4.0, 3.0, 2.0, 1.0, 0.5])
        ]),
    )
    repository.upsert_frame(
        "raw_fina_indicator",
        pd.DataFrame([
            {
                "ts_code": code, "ann_date": announcement,
                "end_date": date(2025, 12, 31), "update_flag": "0",
                "q_ocf_to_sales": cash,
            }
            for code, cash in zip(codes, [1.0, 1.0, 1.0, 1.0, 1.0, -1.0])
        ]),
    )
    repository.close()
    d6 = tmp_path / "d6"
    d6.mkdir()
    pd.DataFrame({
        "ts_code": codes,
        "trade_date": pd.to_datetime([signal_day] * len(codes)),
        "industry": ["same"] * len(codes),
        "strict_excess": [0.1] * len(codes),
    }).to_parquet(d6 / "panel-2026.parquet", index=False)
    events = pd.DataFrame({
        "signal_id": ["double5", "double5"],
        "ts_code": ["600004.SH", "600005.SH"],
        "signal_date": pd.to_datetime([signal_day, signal_day]),
        "slot_return": [1.0, 1.0],
        "period": ["confirmation", "confirmation"],
    })

    result = build_cash_value_events(database, d6, events).set_index("ts_code")

    assert result.loc["600004.SH", "factor_score"] == 1.0
    assert bool(result.loc["600004.SH", "factor_hit"])
    assert pd.isna(result.loc["600005.SH", "factor_score"])
    assert not bool(result.loc["600005.SH", "factor_hit"])
