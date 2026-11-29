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


class _NoExitRules:
    def should_exit(self, *args):
        return None


class _Market:
    def __init__(
        self,
        trade_date: date,
        *,
        close: float = 10.0,
        up_limit: float = 11.0,
    ):
        self._bar = pd.Series(
            {
                "ts_code": "600000.SH",
                "trade_date": trade_date,
                "open": close,
                "close": close,
                "continuous_close": close,
                "up_limit": up_limit,
                "is_entry_eligible": True,
            }
        )

    def bar(self, trade_date, ts_code):
        return self._bar

    def close_prices(self, trade_date, field="close"):
        return {"600000.SH": 10.0}


class _TwoStockMarket:
    def __init__(self, trade_date: date):
        self._bars = {
            "600000.SH": pd.Series(
                {
                    "ts_code": "600000.SH",
                    "trade_date": trade_date,
                    "open": 10.0,
                    "close": 10.0,
                    "continuous_close": 10.0,
                    "is_entry_eligible": True,
                }
            ),
            "000001.SZ": pd.Series(
                {
                    "ts_code": "000001.SZ",
                    "trade_date": trade_date,
                    "open": 20.0,
                    "close": 20.0,
                    "continuous_close": 20.0,
                    "is_entry_eligible": True,
                }
            ),
        }

    def bar(self, trade_date, ts_code):
        return self._bars[ts_code]

    def close_prices(self, trade_date, field="close"):
        return {
            code: float(bar[field]) for code, bar in self._bars.items()
        }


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


def _event_spec() -> StrategySpec:
    return StrategySpec.model_validate(
        {
            "strategy_id": "event-study",
            "version": "1.0.0",
            "universe": "current_mainboard_non_st",
            "factors": [{"name": "price.ma", "version": "1.0.0"}],
            "entry": {"field": "price.ma.ma", "op": "gt", "value": 100},
            "exit_profile": "zg_swing_v1",
            "ranking": {"field": "price.ma.ma", "direction": "desc"},
            "portfolio": {
                "max_positions": 1,
                "target_weight": 1.0,
                "initial_capital": 100_000,
            },
            "execution": {"signal_at": "close", "fill_at": "next_open"},
        }
    )


def _mixed_execution_spec() -> StrategySpec:
    return StrategySpec.model_validate(
        {
            "strategy_id": "b2-research",
            "version": "1.0.0",
            "universe": "current_mainboard_non_st",
            "factors": [{"name": "price.ma", "version": "1.0.0"}],
            "entry": {"field": "price.ma.ma", "op": "gt", "value": 100},
            "exit_profile": "zg_swing_v1",
            "execution": {
                "signal_at": "close",
                "fill_at": "next_open",
                "entry_fill_at": "same_close_with_limit_fallback",
                "exit_fill_at": "next_open",
            },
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


def test_same_close_research_can_use_raw_close_with_next_open_exits() -> None:
    trade_date = date(2024, 1, 3)
    signal_frame = pd.DataFrame(
        {"ts_code": ["600000.SH"], "trade_date": [trade_date], "price.ma.ma": [200.0]}
    )
    executor = _SignalExecutor(
        _spec("same_close"),
        signal_frame,
        _NoExitRules(),
        CostModel(),
        same_close_price_field="close",
    )

    orders = executor(trade_date, Portfolio(100_000), _Market(trade_date))

    assert len(orders) == 1
    assert orders[0].price_field == "close"


def test_mixed_execution_uses_close_for_entry_and_open_for_exit() -> None:
    trade_date = date(2024, 1, 3)
    signal_frame = pd.DataFrame(
        {
            "ts_code": ["600000.SH"],
            "trade_date": [trade_date],
            "price.ma.ma": [200.0],
        }
    )
    entry_executor = _SignalExecutor(
        _mixed_execution_spec(), signal_frame, _NoExitRules(), CostModel()
    )
    entry_orders = entry_executor(
        trade_date, Portfolio(100_000), _Market(trade_date)
    )

    assert len(entry_orders) == 1
    assert entry_orders[0].side == OrderSide.BUY
    assert entry_orders[0].price_field == "close"

    exit_frame = signal_frame.assign(**{"price.ma.ma": 0.0})
    exit_executor = _SignalExecutor(
        _mixed_execution_spec(), exit_frame, _Rules(), CostModel()
    )
    portfolio = Portfolio(100_000)
    portfolio.positions["600000.SH"] = Position(
        shares=900, cost_amount=9_000, last_buy_date=date(2024, 1, 2)
    )
    exit_orders = exit_executor(trade_date, portfolio, _Market(trade_date))

    assert len(exit_orders) == 1
    assert exit_orders[0].side == OrderSide.SELL
    assert exit_orders[0].price_field == "open"


def test_mixed_execution_retargets_limit_close_entry_to_nonpersistent_open() -> None:
    trade_date = date(2024, 1, 3)
    signal_frame = pd.DataFrame(
        {
            "ts_code": ["600000.SH"],
            "trade_date": [trade_date],
            "price.ma.ma": [200.0],
        }
    )
    executor = _SignalExecutor(
        _mixed_execution_spec(), signal_frame, _NoExitRules(), CostModel()
    )

    orders = executor(
        trade_date,
        Portfolio(100_000),
        _Market(trade_date, close=11.0, up_limit=11.0),
    )

    assert len(orders) == 1
    assert orders[0].price_field == "open"
    assert orders[0].persistent is False


def test_event_mode_ignores_cross_stock_position_limit_and_uses_fixed_notional() -> None:
    trade_date = date(2024, 1, 3)
    signal_frame = pd.DataFrame(
        {
            "ts_code": ["600000.SH", "000001.SZ"],
            "trade_date": [trade_date, trade_date],
            "price.ma.ma": [200.0, 190.0],
        }
    )
    executor = _SignalExecutor(
        _event_spec(),
        signal_frame,
        _NoExitRules(),
        CostModel(),
        ignore_position_limit=True,
        fixed_entry_notional=100_000.0,
    )

    orders = executor(
        trade_date,
        Portfolio(1_000_000_000_000.0),
        _TwoStockMarket(trade_date),
    )

    assert [(order.ts_code, order.quantity) for order in orders] == [
        ("600000.SH", 10_000),
        ("000001.SZ", 5_000),
    ]


def test_event_mode_does_not_reenter_a_stock_that_is_already_open() -> None:
    trade_date = date(2024, 1, 3)
    signal_frame = pd.DataFrame(
        {
            "ts_code": ["600000.SH", "000001.SZ"],
            "trade_date": [trade_date, trade_date],
            "price.ma.ma": [200.0, 190.0],
        }
    )
    executor = _SignalExecutor(
        _event_spec(),
        signal_frame,
        _NoExitRules(),
        CostModel(),
        ignore_position_limit=True,
        fixed_entry_notional=100_000.0,
    )
    portfolio = Portfolio(1_000_000_000_000.0)
    portfolio.positions["600000.SH"] = Position(
        shares=100,
        cost_amount=1_000.0,
        last_buy_date=date(2024, 1, 2),
    )

    orders = executor(
        trade_date,
        portfolio,
        _TwoStockMarket(trade_date),
    )

    assert [order.ts_code for order in orders if order.side == OrderSide.BUY] == [
        "000001.SZ"
    ]
