"""tests/quant/factors 共享夹具：确定性标准 K 线构造器。"""
from __future__ import annotations

from datetime import date, timedelta
from typing import Sequence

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
    closes: Sequence[float],
    volumes: Sequence[float] | None = None,
    ts_code: str = "600000.SH",
    start: date = date(2024, 1, 2),
    adj_factor: float = 1.0,
) -> pd.DataFrame:
    """由收盘价序列构造单只股票的标准 K 线面板（连续复权价 = 原始价 × 复权因子）。"""
    n = len(closes)
    closes = np.asarray(closes, dtype=float)
    if volumes is None:
        volumes = np.full(n, 100_000.0)
    volumes = np.asarray(volumes, dtype=float)

    opens = closes * 0.995
    highs = np.maximum(opens, closes) * 1.01
    lows = np.minimum(opens, closes) * 0.99
    dates = trading_dates(n, start)
    pre_close = np.concatenate([[closes[0]], closes[:-1]])

    return pd.DataFrame(
        {
            "ts_code": ts_code,
            "trade_date": dates,
            "open": opens,
            "high": highs,
            "low": lows,
            "close": closes,
            "pre_close": pre_close,
            "volume_shares": volumes,
            "amount_yuan": volumes * closes,
            "adj_factor": adj_factor,
            "continuous_open": opens * adj_factor,
            "continuous_high": highs * adj_factor,
            "continuous_low": lows * adj_factor,
            "continuous_close": closes * adj_factor,
            "up_limit": np.round(closes * 1.1, 2),
            "down_limit": np.round(closes * 0.9, 2),
            "limit_status": 0,
            "is_suspended": False,
            "is_st_approx": False,
            "is_tradable": True,
            "is_entry_eligible": True,
        }
    )


def random_walk_bars(
    seed: int,
    n: int = 300,
    ts_code: str = "600000.SH",
) -> pd.DataFrame:
    """确定性随机游走行情，用于黄金样本与截断不变性测试。"""
    rng = np.random.default_rng(seed)
    returns = rng.normal(0.0005, 0.02, n)
    closes = 10.0 * np.cumprod(1.0 + returns)
    volumes = rng.lognormal(11.5, 0.6, n)
    return make_bars(closes, volumes, ts_code=ts_code)


@pytest.fixture
def walk_bars() -> pd.DataFrame:
    return random_walk_bars(42, 300)
