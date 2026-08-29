from __future__ import annotations

from datetime import date

import pandas as pd

from core.quant.contracts import OrderSide, Signal
from core.quant.engine.costs import CostModel
from core.quant.engine.events import risk_exit_order
from core.quant.engine.portfolio import Portfolio, Position
from core.quant.service import _SignalExecutor
from core.quant.strategy.models import StrategySpec
from core.quant.strategy.zg_exit import ExitAction


class _Rules:
    def should_exit(self, *args):
        return ExitAction("s1_small", 0.5)


class _Market:
    def __init__(self, trade_date: date):
        self._bar = pd.Series(
            {
                "ts_code": "600000.SH",
                "trade_date": trade_date,
                "close": 10.0,
                "continuous_close": 10.0,
                "is_entry_eligible": True,
            }
        )

    def bar(self, trade_date, ts_code):
        return self._bar

    def close_prices(self, trade_date, field="close"):
        return {"600000.SH": 10.0}


def _spec(fill_at: str = "next_open") -> StrategySpec:
    return StrategySpec.model_validate(
        {
            "strategy_id": "partial-exit",
            "version": "1.0.0",
            "universe": "current_mainboard_non_st",
            "factors": [{"name": "price.ma", "version": "1.0.0"}],
            "entry": {"field": "price.ma.ma", "op": "gt", "value": 100},
            "exit_profile": "zg_swing_v1",
            "execution": {"signal_at": "close", "fill_at": fill_at},
        }
    )


def test_partial_exit_is_lot_rounded_and_carries_reason() -> None:
    trade_date = date(2024, 1, 3)
    signal_frame = pd.DataFrame(
        {"ts_code": ["600000.SH"], "trade_date": [trade_date], "price.ma.ma": [0.0]}
    )
    executor = _SignalExecutor(_spec(), signal_frame, _Rules(), CostModel())
    portfolio = Portfolio(100_000)
    portfolio.positions["600000.SH"] = Position(
        shares=900, cost_amount=9_000, last_buy_date=date(2024, 1, 2)
    )

    orders = executor(trade_date, portfolio, _Market(trade_date))

    assert len(orders) == 1
    assert orders[0].quantity == 400
    assert orders[0].reason == "s1_small"


def test_pending_exit_is_not_duplicated_before_position_changes() -> None:
    trade_date = date(2024, 1, 3)
    signal_frame = pd.DataFrame(
        {"ts_code": ["600000.SH"], "trade_date": [trade_date], "price.ma.ma": [0.0]}
    )
    executor = _SignalExecutor(_spec(), signal_frame, _Rules(), CostModel())
    portfolio = Portfolio(100_000)
    portfolio.positions["600000.SH"] = Position(
        shares=900, cost_amount=9_000, last_buy_date=date(2024, 1, 2)
    )

    first = executor(trade_date, portfolio, _Market(trade_date))
    second = executor(trade_date, portfolio, _Market(trade_date))

    assert len(first) == 1
    assert second == []


def test_pending_bonus_shares_still_occupy_a_position_slot() -> None:
    trade_date = date(2024, 1, 3)
    signal_frame = pd.DataFrame(
        {
            "ts_code": ["600000.SH"],
            "trade_date": [trade_date],
            "price.ma.ma": [200.0],
        }
    )
    executor = _SignalExecutor(_spec(), signal_frame, _Rules(), CostModel())
    portfolio = Portfolio(100_000)
    portfolio.positions["600000.SH"] = Position(
        shares=0,
        pending_shares=100,
        cost_amount=1_000,
        last_buy_date=date(2024, 1, 2),
    )

    orders = executor(trade_date, portfolio, _Market(trade_date))

    assert orders == []


def test_exit_reason_reaches_fill() -> None:
    signal = Signal(
        ts_code="600000.SH",
        signal_date=date(2024, 1, 2),
        side=OrderSide.SELL,
        score=0.0,
        reason="didi_stop",
    )

    order = risk_exit_order(signal, date(2024, 1, 3), 100)

    assert order.reason == "didi_stop"


def test_same_close_strategy_marks_entry_and_exit_orders_for_close() -> None:
    trade_date = date(2024, 1, 3)
    signal_frame = pd.DataFrame(
        {"ts_code": ["600000.SH"], "trade_date": [trade_date], "price.ma.ma": [0.0]}
    )
    executor = _SignalExecutor(
        _spec("same_close"), signal_frame, _Rules(), CostModel()
    )
    portfolio = Portfolio(100_000)
    portfolio.positions["600000.SH"] = Position(
        shares=900, cost_amount=9_000, last_buy_date=date(2024, 1, 2)
    )

    orders = executor(trade_date, portfolio, _Market(trade_date))

    assert len(orders) == 1
    assert orders[0].price_field == "continuous_close"
