"""Active free-float market-value proxy features."""

from __future__ import annotations

import numpy as np
import pandas as pd

from core.quant.errors import QuantError


REQUIRED_COLUMNS = {
    "ts_code",
    "trade_date",
    "turnover_rate_f",
    "free_share",
    "close",
}


def active_free_float_mv_proxy(panel: pd.DataFrame, window: int) -> pd.DataFrame:
    """Estimate active free-float market value with a no-cross-symbol rolling product.

    ``turnover_rate_f`` is interpreted as percent free-float turnover.  For each
    stock and trailing window, ``active_ratio_N = 1 - product(1 - q)`` where
    ``q = clip(turnover_rate_f / 100, 0, 1)``.  The result keeps stock-day rows
    and also reports the daily aggregate proxy on every row for that date.
    """

    if window <= 0:
        raise QuantError("active free-float proxy window must be positive")
    _require_columns(panel)

    frame = panel.copy(deep=True).sort_values(["trade_date", "ts_code"], kind="mergesort")
    frame["trade_date"] = pd.to_datetime(frame["trade_date"]).dt.normalize()
    frame["_q"] = (pd.to_numeric(frame["turnover_rate_f"], errors="coerce") / 100.0).clip(0.0, 1.0)
    frame["_survival"] = 1.0 - frame["_q"]

    ratio_col = f"active_ratio_{window}d"
    proxy_col = f"active_free_float_mv_proxy_{window}d"

    by_symbol = frame.sort_values(["ts_code", "trade_date"], kind="mergesort").groupby("ts_code", sort=False)
    active_ratio = by_symbol["_survival"].transform(
        lambda s: 1.0 - s.rolling(window, min_periods=window).apply(np.prod, raw=True)
    )
    frame[ratio_col] = active_ratio
    frame["_row_proxy"] = (
        pd.to_numeric(frame["free_share"], errors="coerce")
        * pd.to_numeric(frame["close"], errors="coerce")
        * frame[ratio_col]
    )
    daily_proxy = frame.groupby("trade_date", sort=True)["_row_proxy"].sum(min_count=1)
    frame[proxy_col] = frame["trade_date"].map(daily_proxy)

    return frame[["trade_date", "ts_code", ratio_col, proxy_col]].sort_values(
        ["trade_date", "ts_code"],
        kind="mergesort",
    ).reset_index(drop=True)


def _require_columns(panel: pd.DataFrame) -> None:
    missing = sorted(REQUIRED_COLUMNS.difference(panel.columns))
    if missing:
        raise QuantError(f"active free-float proxy panel missing required columns: {missing}")
