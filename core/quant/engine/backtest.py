"""回测编排：时间推进、订单生命周期与净值记录。

时间规则（设计书 §9.1）：
- 只使用交易日 t 收盘及之前可见的数据生成信号（由 ``signal_provider``
  在收盘后调用保证）；
- 订单默认在 t+1 开盘撮合；
- 普通入场订单当日未成交即失效；风险退出订单保持待卖，直到首个允许
  卖出的交易日（停牌/跌停锁死时继续等待）。

``signal_provider(trade_date, portfolio, market)`` 返回下一交易日执行的
订单列表；引擎不关心信号如何产生，从而与策略层解耦。
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date

import pandas as pd

from core.quant.contracts import (
    Fill,
    OrderDecision,
    OrderRequest,
    OrderStatus,
    RejectReason,
)
from core.quant.engine.broker import Broker
from core.quant.engine.costs import CostModel
from core.quant.engine.portfolio import Portfolio, equity_frame

#: 信号提供者：收盘后调用，返回下一交易日执行的订单。
SignalProvider = Callable[[date, Portfolio, "MarketView"], list[OrderRequest]]

#: 这些拒单原因意味着订单永远无法成交，持久订单也直接放弃。
_FATAL_REJECT_REASONS = frozenset(
    {RejectReason.INVALID_LOT, RejectReason.INSUFFICIENT_POSITION}
)


class MarketView:
    """按日组织的行情视图：date -> ts_code -> 行(Series)。"""

    def __init__(self) -> None:
        self._by_date: dict[date, dict[str, pd.Series]] = {}
        self.dates: list[date] = []

    @classmethod
    def from_records(cls, bars: pd.DataFrame) -> "MarketView":
        view = cls()
        for _, row in bars.iterrows():
            view._by_date.setdefault(row["trade_date"], {})[row["ts_code"]] = row
        view.dates = sorted(view._by_date)
        return view

    def bar(self, trade_date: date, ts_code: str) -> pd.Series | None:
        return self._by_date.get(trade_date, {}).get(ts_code)

    def close_prices(self, trade_date: date) -> dict[str, float]:
        return {
            ts_code: float(row["close"])
            for ts_code, row in self._by_date.get(trade_date, {}).items()
        }


@dataclass
class BacktestResult:
    """回测产物：订单决策、成交、净值曲线与统计。"""

    equity_curve: pd.DataFrame
    decisions: list[OrderDecision] = field(default_factory=list)
    orders: list[OrderRequest] = field(default_factory=list)
    fills: list[Fill] = field(default_factory=list)
    final_portfolio: Portfolio | None = None

    @property
    def fill_count(self) -> int:
        return len(self.fills)

    @property
    def reject_counts(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for decision in self.decisions:
            if decision.status == OrderStatus.REJECTED and decision.reject_reason:
                key = decision.reject_reason.value
                counts[key] = counts.get(key, 0) + 1
        return dict(sorted(counts.items()))


class BacktestEngine:
    """逐日推进的日线回测引擎。"""

    def __init__(
        self,
        bars: pd.DataFrame,
        initial_capital: float,
        cost_model: CostModel | None = None,
    ):
        self.market = MarketView.from_records(bars)
        self.cost_model = cost_model if cost_model is not None else CostModel()
        self.broker = Broker(self.cost_model)
        self.initial_capital = initial_capital

    def run(self, signal_provider: SignalProvider) -> BacktestResult:
        portfolio = Portfolio(initial_capital=self.initial_capital)
        result = BacktestResult(
            equity_curve=pd.DataFrame(),
            final_portfolio=portfolio,
        )
        equity_rows: list[dict] = []
        pending_entries: list[OrderRequest] = []
        persistent_exits: list[OrderRequest] = []
        dates = self.market.dates

        for day_index, trade_date in enumerate(dates):
            portfolio.on_new_trading_day(trade_date)

            # 先执行风险退出（释放现金与仓位），再执行普通入场。
            persistent_exits = self._process_orders(
                persistent_exits, trade_date, portfolio, result
            )
            pending_entries = self._process_orders(
                pending_entries, trade_date, portfolio, result
            )

            close_prices = self.market.close_prices(trade_date)
            equity_rows.append(
                {
                    "trade_date": trade_date,
                    "cash": portfolio.cash,
                    "market_value": portfolio.market_value(close_prices),
                    "equity": portfolio.equity(close_prices),
                }
            )

            if day_index + 1 < len(dates):
                next_date = dates[day_index + 1]
                new_orders = signal_provider(trade_date, portfolio, self.market)
                for order in new_orders:
                    order = self._retarget(order, next_date)
                    result.orders.append(order)
                    if order.persistent:
                        persistent_exits.append(order)
                    else:
                        pending_entries.append(order)

        result.equity_curve = equity_frame(equity_rows)
        return result

    def _process_orders(
        self,
        orders: list[OrderRequest],
        trade_date: date,
        portfolio: Portfolio,
        result: BacktestResult,
    ) -> list[OrderRequest]:
        """撮合当前订单列表，返回仍需保留的订单（仅持久订单可能保留）。"""
        remaining: list[OrderRequest] = []
        for order in orders:
            bar = self.market.bar(trade_date, order.ts_code)
            decision = self.broker.execute(order, bar, portfolio)
            result.decisions.append(decision)
            if decision.status == OrderStatus.FILLED:
                portfolio.apply_fill(decision.fill)
                result.fills.append(decision.fill)
                continue
            if order.persistent and decision.reject_reason not in _FATAL_REJECT_REASONS:
                remaining.append(order)
        return remaining

    @staticmethod
    def _retarget(order: OrderRequest, target_date: date) -> OrderRequest:
        return OrderRequest(
            order_id=order.order_id,
            ts_code=order.ts_code,
            side=order.side,
            signal_date=order.signal_date,
            target_date=target_date,
            quantity=order.quantity,
            persistent=order.persistent,
        )
