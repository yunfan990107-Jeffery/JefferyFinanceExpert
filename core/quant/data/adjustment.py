"""Continuous (adjusted) price series without look-ahead.

The continuous price of a day is the raw price multiplied by that same
day's adjustment factor. Because the transform is pointwise, truncating the
frame at any day ``t`` or mutating later factors can never change results
at or before ``t`` — a property the backtest platform relies on.
"""

from __future__ import annotations

import pandas as pd

_PRICE_COLUMNS = ("open", "high", "low", "close")
_ADJ_COLUMN = "adj_factor"


def continuous_prices(
    frame: pd.DataFrame,
    price_columns: tuple[str, ...] = _PRICE_COLUMNS,
    adj_column: str = _ADJ_COLUMN,
) -> pd.DataFrame:
    """Return ``continuous_<col>`` columns computed from same-row factors.

    The input frame is not modified. Missing factors yield missing
    continuous prices rather than silently treating them as 1.0.
    """
    result = pd.DataFrame(index=frame.index)
    factors = frame[adj_column]
    for column in price_columns:
        result[f"continuous_{column}"] = frame[column] * factors
    return result
