"""Label-free historical mainboard inputs for strategy two.

The caller must load standard bars from the raw, read-only repository, not an
old experiment's selected rows. One stock per call keeps recursive indicator
state and observed-history counts explicit.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from core.quant.contracts import STANDARD_BAR_COLUMNS
from core.quant.data.universe import is_mainboard
from core.quant.factors import compute_factor_by_ref


def historical_codes(master: pd.DataFrame) -> list[str]:
    """Include today's delisted/ST records; apply date-specific rights later."""
    return sorted({
        str(row.ts_code) for row in master.itertuples(index=False)
        if is_mainboard(row.ts_code, row.market, row.exchange)
    })


def build_features(bars: pd.DataFrame) -> pd.DataFrame:
    """Return standard bars + causal features, never forward-return labels."""
    if bars.empty or bars.ts_code.nunique() != 1:
        raise ValueError("build_features requires exactly one stock")
    if bars.duplicated(["ts_code", "trade_date"]).any():
        raise ValueError("duplicate stock/date input")
    work = bars.loc[:, list(STANDARD_BAR_COLUMNS)].sort_values("trade_date").reset_index(drop=True).copy()
    continuous = work[["continuous_high", "continuous_low", "continuous_close"]].to_numpy(dtype=float)
    if not np.isfinite(continuous).all() or (continuous <= 0).any():
        raise ValueError("invalid continuous price; audit source rather than impute")
    brick = compute_factor_by_ref("zg.brick.v1", work)
    for column in brick.columns.difference(["ts_code", "trade_date"]):
        work[column] = brick[column].to_numpy()
    close = work.continuous_close
    returns = close.pct_change(fill_method=None)
    work["observed_history"] = np.arange(1, len(work) + 1)
    work["trend20"] = close / close.rolling(20, min_periods=20).mean() - 1.0
    work["vol20"] = returns.rolling(20, min_periods=20).std(ddof=1)
    work["liquidity20"] = np.log1p(work.amount_yuan.rolling(20, min_periods=20).mean())
    work["research_eligible"] = (
        work.is_entry_eligible.fillna(False).astype(bool)
        & (work.observed_history >= 114)
        & np.isfinite(work[["trend20", "vol20", "liquidity20"]]).all(axis=1)
    )
    for output, source in (
        ("entry_naked", "green_to_red"),
        ("entry_basic", "basic_entry_signal"),
        ("entry_strong", "strong_entry_signal"),
    ):
        work[output] = work.research_eligible & work[source].fillna(False).astype(bool)
    return work
