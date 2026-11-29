"""Point-in-time SQL features for D3 signal-quality research."""
from __future__ import annotations

import re
from pathlib import Path

import numpy as np
import pandas as pd

from core.quant.research.signal_quality_catalog import FEATURES

_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _name(value: str) -> str:
    if not _IDENTIFIER.fullmatch(value):
        raise ValueError(f"unsafe SQL identifier: {value!r}")
    return value


def feature_sql(signal_relation: str, database_alias: str = "") -> str:
    signal = _name(signal_relation)
    prefix = f"{_name(database_alias)}." if database_alias else ""
    columns = ",\n       ".join(f"f.{item.feature_id}" for item in FEATURES)
    return f"""
WITH base AS (
    SELECT d.ts_code, d.trade_date, d.open, d.high, d.low, d.close,
           d.pre_close, d.pct_chg, d.vol, d.amount,
           d.close * a.adj_factor AS adjusted_close,
           b.turnover_rate_f, b.volume_ratio, b.limit_status,
           avg(d.amount) OVER w20 AS amount20,
           avg(d.vol) OVER w5_prior AS volume5_prior,
           avg(b.turnover_rate_f) OVER w20 AS turnover20,
           avg(d.close * a.adj_factor) OVER w5 AS ma5,
           avg(d.close * a.adj_factor) OVER w20 AS ma20,
           avg(d.close * a.adj_factor) OVER w60 AS ma60,
           min(d.close * a.adj_factor) OVER w20 AS low20,
           max(d.close * a.adj_factor) OVER w20 AS high20,
           stddev_samp(d.pct_chg) OVER w20 AS volatility20,
           sum(CASE WHEN b.limit_status = 1 THEN 1 ELSE 0 END) OVER w10_prior AS limit_up_10,
           sum(CASE WHEN d.pct_chg > 0 THEN d.vol ELSE 0 END) OVER w10_prior AS up_volume10,
           sum(CASE WHEN d.pct_chg < 0 THEN d.vol ELSE 0 END) OVER w10_prior AS down_volume10,
           lag(d.close * a.adj_factor, 5) OVER w_all AS adjusted_lag5,
           lag(d.close * a.adj_factor, 10) OVER w_all AS adjusted_lag10,
           lag(d.close * a.adj_factor, 20) OVER w_all AS adjusted_lag20,
           lag(d.close * a.adj_factor, 60) OVER w_all AS adjusted_lag60
    FROM {prefix}raw_daily d
    JOIN {prefix}raw_adj_factor a USING (ts_code, trade_date)
    LEFT JOIN {prefix}raw_daily_basic b USING (ts_code, trade_date)
    WINDOW
        w_all AS (PARTITION BY d.ts_code ORDER BY d.trade_date),
        w5 AS (PARTITION BY d.ts_code ORDER BY d.trade_date ROWS BETWEEN 4 PRECEDING AND CURRENT ROW),
        w5_prior AS (PARTITION BY d.ts_code ORDER BY d.trade_date ROWS BETWEEN 5 PRECEDING AND 1 PRECEDING),
        w10_prior AS (PARTITION BY d.ts_code ORDER BY d.trade_date ROWS BETWEEN 10 PRECEDING AND 1 PRECEDING),
        w20 AS (PARTITION BY d.ts_code ORDER BY d.trade_date ROWS BETWEEN 19 PRECEDING AND CURRENT ROW),
        w60 AS (PARTITION BY d.ts_code ORDER BY d.trade_date ROWS BETWEEN 59 PRECEDING AND CURRENT ROW)
), features AS (
    SELECT ts_code, trade_date,
           100 * (adjusted_close / adjusted_lag5 - 1) AS return5,
           100 * (adjusted_close / adjusted_lag10 - 1) AS return10,
           100 * (adjusted_close / adjusted_lag20 - 1) AS return20,
           100 * (adjusted_close / adjusted_lag60 - 1) AS return60,
           100 * (adjusted_close / nullif(ma5, 0) - 1) AS distance_ma5,
           100 * (adjusted_close / nullif(ma20, 0) - 1) AS distance_ma20,
           100 * (adjusted_close / nullif(ma60, 0) - 1) AS distance_ma60,
           (adjusted_close - low20) / nullif(high20 - low20, 0) AS position20,
           vol / nullif(volume5_prior, 0) AS volume_vs_prior5,
           amount / nullif(amount20, 0) AS amount_vs20,
           turnover_rate_f,
           turnover_rate_f / nullif(turnover20, 0) AS turnover_vs20,
           up_volume10 / nullif(down_volume10, 0) AS up_down_volume10,
           pct_chg AS daily_return_pct,
           100 * (high - low) / nullif(pre_close, 0) AS range_pct,
           100 * (open / nullif(pre_close, 0) - 1) AS gap_pct,
           (high - greatest(open, close)) / nullif(high - low, 0) AS upper_shadow_ratio,
           (close - low) / nullif(high - low, 0) AS close_location,
           volatility20,
           limit_up_10
    FROM base
)
SELECT s.ts_code, CAST(s.signal_date AS TIMESTAMP) AS signal_date,
       {columns}
FROM {signal} s
JOIN features f
  ON s.ts_code = f.ts_code AND CAST(s.signal_date AS DATE) = f.trade_date
ORDER BY s.signal_date, s.ts_code
"""


def load_signal_features(connection, signal_relation: str, database_alias: str = "") -> pd.DataFrame:
    result = connection.execute(feature_sql(signal_relation, database_alias)).df()
    expected = ["ts_code", "signal_date", *(item.feature_id for item in FEATURES)]
    result = result.loc[:, expected]
    result["signal_date"] = pd.to_datetime(result.signal_date)
    for column in expected[2:]:
        result[column] = pd.to_numeric(result[column], errors="coerce").replace(
            [np.inf, -np.inf], np.nan
        )
    if result[["ts_code", "signal_date"]].duplicated().any():
        raise ValueError("signal features must be unique by stock and date")
    return result


def write_year_cache(frame: pd.DataFrame, year: int, path: Path) -> dict[str, int]:
    selected = frame.loc[pd.to_datetime(frame.signal_date).dt.year.eq(year)].copy()
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(".partial.parquet")
    selected.to_parquet(temporary, index=False, compression="zstd")
    temporary.replace(target)
    return {"year": int(year), "rows": int(len(selected))}

