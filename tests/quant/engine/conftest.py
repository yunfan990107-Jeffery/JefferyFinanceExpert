"""tests/quant/engine 共享夹具：可控的日线行情构造。"""
from __future__ import annotations

from datetime import date, timedelta

import numpy as np
import pandas as pd
import pytest


def trading_dates(count: int, start: date = date(2024, 1, 2)) -> list[date]:
    dates: list[date] = []
    current = start
    while len(dates) < count:
        if current.weekday() < 5:
            dates.append(current)
        current += timedelta(days=1)
    return dates


def make_bars(
    ts_codes: list[str],
    days: int,
    *,
    base_price: float = 10.0,
    daily_pct: float = 0.0,
    volume: float = 1_000_000.0,
) -> pd.DataFrame:
    """构造多只股票、逐日递增的确定性行情。

    每只股票的开盘价 = base_price × (1+daily_pct)**i，涨跌停按收盘价 10% 设置，
    默认无停牌、可入场、非 ST。
    """
    dates = trading_dates(days)
    rows: list[dict] = []
    for day_index, trade_date in enumerate(dates):
        for ts_code in ts_codes:
            prev_close = base_price * (1.0 + daily_pct) ** max(day_index - 1, 0)
            close = base_price * (1.0 + daily_pct) ** day_index
            open_price = round(prev_close, 4)
            rows.append(
                {
                    "ts_code": ts_code,
                    "trade_date": trade_date,
                    "open": open_price,
                    "high": round(max(open_price, close) * 1.01, 4),
                    "low": round(min(open_price, close) * 0.99, 4),
                    "close": round(close, 4),
                    "pre_close": round(prev_close, 4),
                    "volume_shares": volume,
                    "amount_yuan": volume * close,
                    "adj_factor": 1.0,
                    "up_limit": round(close * 1.1, 4),
                    "down_limit": round(close * 0.9, 4),
                    "limit_status": 0,
                    "is_suspended": False,
                    "is_st_approx": False,
                    "is_tradable": True,
                    "is_entry_eligible": True,
                }
            )
    return pd.DataFrame(rows)


def set_cell(
    bars: pd.DataFrame,
    ts_code: str,
    day_index: int,
    **fields,
) -> pd.DataFrame:
    """覆盖某只股票某日的字段，返回新 DataFrame。"""
    out = bars.copy()
    mask = (out["ts_code"] == ts_code) & (
        out["trade_date"] == out["trade_date"].unique()[day_index]
    )
    for key, value in fields.items():
        out.loc[mask, key] = value
    return out


@pytest.fixture
def bars() -> pd.DataFrame:
    return make_bars(["600000.SH", "000001.SZ"], 40)
