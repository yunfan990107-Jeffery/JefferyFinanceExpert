"""Read unadjusted stock quotes for application charts."""

from datetime import date

import pandas as pd

from core.quant.data.repository import QuantRepository


def load_raw_stock_bars(
    repository: QuantRepository, ts_code: str, end: date, limit: int
) -> pd.DataFrame:
    """Read the latest daily bars through the caller's read-only repository."""
    return repository.connection.execute(
        "SELECT ts_code, trade_date, open, high, low, close, vol, amount "
        "FROM raw_daily WHERE ts_code = ? AND trade_date <= ? "
        "ORDER BY trade_date DESC LIMIT ?",
        [ts_code, end, limit],
    ).fetchdf()
