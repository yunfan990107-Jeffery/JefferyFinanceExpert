from __future__ import annotations

from datetime import date

import pandas as pd

from core.quant.data.repository import QuantRepository
from core.quant.research.book_yield_transfer_study import build_book_yield_events


def test_book_yield_score_is_ranked_on_full_industry_not_signal_subset(tmp_path) -> None:
    database = tmp_path / "quant.duckdb"
    repository = QuantRepository(database)
    repository.initialize()
    day = date(2026, 1, 6)
    repository.upsert_frame(
        "raw_daily_valuation",
        pd.DataFrame(
            [
                {"ts_code": f"60000{i}.SH", "trade_date": day, "pe_ttm": 10, "pb": pb, "ps_ttm": 2, "dv_ttm": 3}
                for i, pb in enumerate([5.0, 4.0, 3.0, 2.0, 1.0])
            ]
        ),
    )
    repository.close()
    d6 = tmp_path / "d6"
    d6.mkdir()
    pd.DataFrame(
        {
            "ts_code": [f"60000{i}.SH" for i in range(5)],
            "trade_date": pd.to_datetime([day] * 5),
            "industry": ["same"] * 5,
            "strict_excess": [0.1] * 5,
        }
    ).to_parquet(d6 / "panel-2026.parquet", index=False)
    events = pd.DataFrame(
        {
            "signal_id": ["double5"],
            "ts_code": ["600004.SH"],
            "signal_date": pd.to_datetime([day]),
            "slot_return": [1.0],
            "period": ["confirmation"],
        }
    )

    result = build_book_yield_events(database, d6, events)

    assert len(result) == 1
    assert result.factor_score.iloc[0] == 1.0
    assert result.factor_hit.iloc[0]
    assert result.strict_excess.iloc[0] == 0.1
