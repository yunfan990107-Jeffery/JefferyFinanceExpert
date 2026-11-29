"""Market data provider abstraction for the quant data platform."""

from __future__ import annotations

from datetime import date
from typing import Protocol

import pandas as pd


class MarketDataProvider(Protocol):
    """Stable read surface over an external market data source.

    Implementations must be pure adapters: they translate provider-native
    payloads into the frames described by the Q1 design and never embed
    factor or backtest logic.
    """

    def stock_basic(self) -> pd.DataFrame: ...

    def trade_calendar(self, start: date, end: date) -> pd.DataFrame: ...

    def name_changes(self) -> pd.DataFrame: ...

    def dividends(self, ts_code: str) -> pd.DataFrame: ...

    def daily(self, trade_date: date) -> pd.DataFrame: ...

    def adj_factor(self, trade_date: date) -> pd.DataFrame: ...

    def daily_basic(self, trade_date: date) -> pd.DataFrame: ...

    def daily_valuation(self, trade_date: date) -> pd.DataFrame: ...

    def moneyflow(self, trade_date: date) -> pd.DataFrame: ...

    def financial_indicators(
        self, ts_code: str, start: date, end: date
    ) -> pd.DataFrame: ...

    def forecasts(
        self, ts_code: str, start: date, end: date
    ) -> pd.DataFrame: ...

    def stock_limits(self, trade_date: date) -> pd.DataFrame: ...

    def suspensions(self, trade_date: date) -> pd.DataFrame: ...

    def index_daily(self, ts_code: str, start: date, end: date) -> pd.DataFrame: ...

    def industry_classify(self, src: str = "SW2021") -> pd.DataFrame: ...

    def industry_members(
        self, index_code: str, level: str = "L1", is_new: str = "Y"
    ) -> pd.DataFrame: ...
