from datetime import date, timedelta

import pandas as pd

from core.quant.contracts import OrderRequest, OrderSide
from core.quant.engine.portfolio import Portfolio, Position
from core.quant.research.matrix import ENGINE_BAR_COLUMNS
from core.quant.research.strategy_one_addition_study import (
    EntryState,
    OriginalEntryExitRules,
    SplitAddExecutor,
    addition_engine_bars,
)


class Market:
    def __init__(self) -> None:
        self.bars = {
            date(2020, 1, 2): {"close": 100.0, "continuous_close": 100.0,
                              "continuous_high": 101.0, "is_entry_eligible": True},
            date(2020, 1, 3): {"close": 100.0, "continuous_close": 100.0,
                              "continuous_high": 102.0, "is_entry_eligible": True},
            date(2020, 1, 6): {"close": 104.0, "continuous_close": 104.0,
                              "continuous_high": 105.0, "is_entry_eligible": True},
            date(2020, 1, 7): {"close": 105.0, "continuous_close": 105.0,
                              "continuous_high": 106.0, "is_entry_eligible": True},
        }

    def bar(self, trade_date: date, ts_code: str) -> pd.Series:
        assert ts_code == "000001.SZ"
        return pd.Series(self.bars[trade_date])

    def close_prices(self, trade_date: date, field: str = "close") -> dict[str, float]:
        return {"000001.SZ": self.bars[trade_date][field]}


def test_split_entry_adds_once_after_confirmed_breakout() -> None:
    first_day = date(2020, 1, 2)
    initial = OrderRequest(
        order_id="entry-1", ts_code="000001.SZ", side=OrderSide.BUY,
        signal_date=first_day, target_date=first_day, quantity=1_000,
        reason="entry", price_field="open",
    )
    raw = lambda day, portfolio, market: [initial] if day == first_day else []
    executor = SplitAddExecutor(raw, lot_size=100, add_enabled=True)
    portfolio = Portfolio(initial_capital=1_000_000.0)
    market = Market()

    entry_orders = executor(first_day, portfolio, market)
    assert len(entry_orders) == 1
    assert entry_orders[0].quantity == 500

    portfolio.positions["000001.SZ"] = Position(
        shares=500, cost_amount=50_000.0, last_buy_date=date(2020, 1, 3)
    )
    portfolio.cash = 950_000.0
    assert executor(date(2020, 1, 3), portfolio, market) == []
    add_orders = executor(date(2020, 1, 6), portfolio, market)
    assert len(add_orders) == 1
    assert add_orders[0].reason == "add_confirmation"
    assert add_orders[0].side == OrderSide.BUY
    assert add_orders[0].quantity <= 400  # 10% total exposure cap at the signal close
    assert executor(date(2020, 1, 7), portfolio, market) == []
    assert executor.audit["add_orders"] == 1


def test_holding_clock_uses_first_fill_after_addition() -> None:
    first_fill = date(2020, 1, 2)
    states = {
        "000001.SZ": EntryState(
            signal_date=date(2019, 12, 31),
            signal_high=100.0,
            first_fill_date=first_fill,
        )
    }
    rules = object.__new__(OriginalEntryExitRules)
    rules.entry_states = states
    dates = [first_fill + timedelta(days=i) for i in range(30)]
    rules._bars_by_code = {"000001.SZ": pd.DataFrame({"trade_date": dates})}
    position = Position(
        shares=1_000, cost_amount=100_000.0,
        last_buy_date=first_fill + timedelta(days=5),
    )

    assert rules._holding_days("000001.SZ", dates[19], position) == 20


def test_addition_bar_projection_keeps_adjusted_signal_high() -> None:
    trade_date = date(2020, 1, 2)
    input_bars = pd.DataFrame({column: [1] for column in ENGINE_BAR_COLUMNS})
    input_bars["trade_date"] = [trade_date]
    input_bars["continuous_high"] = [105.0]

    result = addition_engine_bars(input_bars, trade_date)

    assert result.loc[0, "continuous_high"] == 105.0
