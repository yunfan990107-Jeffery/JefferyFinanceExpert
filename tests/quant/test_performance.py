from __future__ import annotations

import time
import tracemalloc

import numpy as np
import pandas as pd

from core.quant.contracts import STANDARD_BAR_COLUMNS
from core.quant.factors.registry import compute_factor_by_ref

N_CODES = 200
N_DAYS = 1260  # 5 年 × 252 交易日
FACTOR_REFS = ("zg.b1.v1", "zg.brick.v1", "price_volume.double_up_five.v1")

PERFORMANCE_BUDGET_SECONDS = 60.0
PERFORMANCE_BUDGET_BYTES = 2 * 1024**3


def _make_bars() -> pd.DataFrame:
    rng = np.random.default_rng(42)
    dates = pd.bdate_range("2021-01-04", periods=N_DAYS)
    codes = [f"{600000 + index}.SH" for index in range(N_CODES)]

    pieces: list[pd.DataFrame] = []
    for code_index, ts_code in enumerate(codes):
        base = 10.0 + (code_index % 50) * 2.0
        returns = rng.normal(0.0005, 0.02, N_DAYS)
        close = base * np.cumprod(1.0 + returns)
        open_price = close * (1.0 + rng.normal(0.0, 0.005, N_DAYS))
        high = np.maximum(open_price, close) * (
            1.0 + np.abs(rng.normal(0.0, 0.003, N_DAYS))
        )
        low = np.minimum(open_price, close) * (
            1.0 - np.abs(rng.normal(0.0, 0.003, N_DAYS))
        )
        pre_close = np.concatenate([[base], close[:-1]])
        pieces.append(
            pd.DataFrame(
                {
                    "ts_code": ts_code,
                    "trade_date": dates,
                    "open": open_price,
                    "high": high,
                    "low": low,
                    "close": close,
                    "pre_close": pre_close,
                    "volume_shares": rng.integers(1e6, 1e8, N_DAYS).astype(float),
                    "amount_yuan": rng.uniform(1e8, 1e9, N_DAYS),
                    "adj_factor": 1.0,
                    "continuous_open": open_price,
                    "continuous_high": high,
                    "continuous_low": low,
                    "continuous_close": close,
                    "up_limit": np.round(pre_close * 1.1, 2),
                    "down_limit": np.round(pre_close * 0.9, 2),
                    "limit_status": 0,
                    "is_suspended": False,
                    "is_st_approx": False,
                    "is_tradable": True,
                    "is_entry_eligible": True,
                }
            )
        )
    return pd.concat(pieces, ignore_index=True).loc[:, list(STANDARD_BAR_COLUMNS)]


def test_factor_performance_within_budget() -> None:
    """200 只股票、5 年日线、三组首批因子的基准测试（设计书 §14.4）。"""
    bars = _make_bars()
    assert len(bars) == N_CODES * N_DAYS

    tracemalloc.start()
    started = time.perf_counter()
    try:
        for ref in FACTOR_REFS:
            frame = compute_factor_by_ref(ref, bars)
            assert len(frame) == len(bars)
    finally:
        elapsed = time.perf_counter() - started
        _, peak_bytes = tracemalloc.get_traced_memory()
        tracemalloc.stop()

    print(
        f"\n[performance] {N_CODES} codes x {N_DAYS} days, "
        f"3 factor groups: {elapsed:.2f}s, peak {peak_bytes / 1e6:.0f} MB"
    )
    assert elapsed < PERFORMANCE_BUDGET_SECONDS, (
        f"factor computation took {elapsed:.1f}s, "
        f"budget {PERFORMANCE_BUDGET_SECONDS}s"
    )
    assert peak_bytes < PERFORMANCE_BUDGET_BYTES, (
        f"peak memory {peak_bytes / 1e6:.0f} MB exceeds 2 GB budget"
    )
