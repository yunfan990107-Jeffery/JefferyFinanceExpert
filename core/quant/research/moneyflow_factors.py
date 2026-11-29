"""Point-in-time order-size imbalance factors for D9."""
from __future__ import annotations

import numpy as np
import pandas as pd


FACTOR_IDS = (
    "large_imbalance_1",
    "large_imbalance_3",
    "large_imbalance_5",
    "large_persistence_5",
    "size_spread_1",
    "size_spread_5",
    "small_imbalance_5",
)

AMOUNT_COLUMNS = tuple(
    f"{side}_{size}_amount"
    for size in ("sm", "md", "lg", "elg")
    for side in ("buy", "sell")
)


def _rolling_sum(frame: pd.DataFrame, column: str, window: int) -> pd.Series:
    return (
        frame.groupby("ts_code", sort=False)[column]
        .rolling(window, min_periods=window)
        .sum()
        .reset_index(level=0, drop=True)
    )


def compute_moneyflow_factors(frame: pd.DataFrame) -> pd.DataFrame:
    """Compute the seven frozen factors without using future observations."""
    required = {"ts_code", "trade_date", *AMOUNT_COLUMNS}
    missing = required.difference(frame.columns)
    if missing:
        raise ValueError(f"missing moneyflow columns: {sorted(missing)}")
    result = frame.loc[:, ["ts_code", "trade_date", *AMOUNT_COLUMNS]].copy()
    result["trade_date"] = pd.to_datetime(result.trade_date)
    if result[["ts_code", "trade_date"]].duplicated().any():
        raise ValueError("moneyflow rows must be unique by stock and date")
    result = result.sort_values(["ts_code", "trade_date"], kind="mergesort")
    amounts = result.loc[:, AMOUNT_COLUMNS].apply(pd.to_numeric, errors="coerce")
    result["_gross"] = amounts.sum(axis=1, min_count=len(AMOUNT_COLUMNS))
    result["_large_net"] = (
        amounts.buy_lg_amount + amounts.buy_elg_amount
        - amounts.sell_lg_amount - amounts.sell_elg_amount
    )
    result["_small_net"] = amounts.buy_sm_amount - amounts.sell_sm_amount
    valid = result._gross.gt(0)
    result["large_imbalance_1"] = result._large_net.div(result._gross).where(valid)
    result["size_spread_1"] = (
        (result._large_net - result._small_net).div(result._gross).where(valid)
    )
    for window in (3, 5):
        gross = _rolling_sum(result, "_gross", window)
        large = _rolling_sum(result, "_large_net", window)
        result[f"large_imbalance_{window}"] = large.div(gross).where(gross.gt(0))
    gross5 = _rolling_sum(result, "_gross", 5)
    small5 = _rolling_sum(result, "_small_net", 5)
    large5 = _rolling_sum(result, "_large_net", 5)
    result["small_imbalance_5"] = small5.div(gross5).where(gross5.gt(0))
    result["size_spread_5"] = (large5 - small5).div(gross5).where(gross5.gt(0))
    result["_large_positive"] = result._large_net.gt(0).where(valid)
    result["large_persistence_5"] = (
        result.groupby("ts_code", sort=False)["_large_positive"]
        .rolling(5, min_periods=5)
        .mean()
        .reset_index(level=0, drop=True)
    )
    columns = ["ts_code", "trade_date", *FACTOR_IDS]
    output = result.loc[:, columns].replace([np.inf, -np.inf], np.nan)
    return output.sort_values(["trade_date", "ts_code"], kind="mergesort").reset_index(drop=True)
