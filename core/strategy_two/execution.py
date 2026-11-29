"""Independent brick policy adapter over the frozen raw-price engine.

Use run_policy, not a naked provider/engine pairing: the observing broker
tracks partial fills and newly listed bonus shares without duplicate exits.
No strategy-one provider or exit rule is modified.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date

import pandas as pd

from core.quant.contracts import OrderRequest, OrderSide, OrderStatus
from core.quant.engine.backtest import BacktestEngine
from core.quant.engine.broker import Broker
from core.quant.engine.costs import CostModel
from core.strategy_two.costs import HistoricalCostSchedule


class BrickSignalProvider:
    def __init__(self, features: pd.DataFrame, *, entry_field="entry_basic", horizon=5,
                 exit_mode="fixed", entry_notional=100_000.0, lot_size=100,
                 trade_dates=None):
        if not isinstance(horizon, int) or horizon < 1:
            raise ValueError("horizon must be a positive integer")
        if exit_mode not in {"fixed", "first_non_red"}:
            raise ValueError("unsupported exit_mode")
        if entry_notional <= 0 or lot_size <= 0:
            raise ValueError("entry_notional/lot_size must be positive")
        if features.duplicated(["ts_code", "trade_date"]).any():
            raise ValueError("duplicate stock/date input")
        self.horizon, self.exit_mode = horizon, exit_mode
        self.entry_notional, self.lot_size = entry_notional, lot_size
        dates = sorted(features.trade_date.unique()) if trade_dates is None else sorted(set(trade_dates))
        self._date_index = {day: index for index, day in enumerate(dates)}
        self._color = features.set_index(["ts_code", "trade_date"])["is_red"].to_dict()
        self._candidates = defaultdict(list)
        work = features.loc[features[entry_field].fillna(False)].sort_values(["trade_date", "ts_code"])
        for row in work.itertuples(index=False):
            self._candidates[row.trade_date].append(str(row.ts_code))
        self._pending_exit = defaultdict(int)
        self._exit_intent = set()
        self._serial = 0
        self._used = False

    def on_fill(self, fill):
        if fill.side == OrderSide.SELL:
            self._pending_exit[fill.ts_code] = max(0, self._pending_exit[fill.ts_code] - fill.quantity)

    def _order(self, code, day, side, quantity, reason):
        self._serial += 1
        return OrderRequest(
            order_id=f"s2-{self._serial}", ts_code=code, side=side,
            signal_date=day, target_date=day, quantity=quantity,
            persistent=side == OrderSide.SELL, reason=reason, price_field="open",
        )

    def __call__(self, day: date, portfolio, market):
        orders = []
        for code, position in portfolio.positions.items():
            if position.total_shares <= 0:
                self._pending_exit.pop(code, None)
                self._exit_intent.discard(code)
                continue
            if position.shares <= 0 or self._pending_exit[code] > 0:
                continue
            if position.last_buy_date not in self._date_index:
                raise ValueError("buy date missing from supplied trading calendar")
            age = self._date_index[day] - self._date_index[position.last_buy_date] + 1
            color = self._color.get((code, day))
            non_red = color is not None and not pd.isna(color) and not bool(color)
            should_sell = age >= self.horizon if self.exit_mode == "fixed" else non_red
            # Locked shares are observed at this close, not sold at this close.
            if should_sell or code in self._exit_intent:
                self._exit_intent.add(code)
                self._pending_exit[code] = position.shares
                orders.append(self._order(
                    code, day, OrderSide.SELL, position.shares,
                    f"fixed_{self.horizon}" if self.exit_mode == "fixed" else "brick_first_non_red",
                ))
        for code in self._candidates.get(day, ()):
            position = portfolio.positions.get(code)
            if position is not None and position.total_shares > 0:
                continue
            bar = market.bar(day, code)
            if bar is None or not bool(bar.get("is_entry_eligible", False)):
                continue
            quantity = int(self.entry_notional / float(bar["close"]) / self.lot_size) * self.lot_size
            if quantity:
                orders.append(self._order(code, day, OrderSide.BUY, quantity, "brick_entry"))
        return orders


class _ObservingBroker(Broker):
    def __init__(self, costs, provider):
        super().__init__(costs)
        self.provider = provider
        self.schedule = HistoricalCostSchedule(costs)

    def execute(self, order, bar, portfolio):
        if bar is not None:
            self.cost_model = self.schedule.at(bar["trade_date"])
        decision = super().execute(order, bar, portfolio)
        if decision.status == OrderStatus.FILLED:
            self.provider.on_fill(decision.fill)
        return decision


def run_policy(bars: pd.DataFrame, provider: BrickSignalProvider, *,
               initial_capital=1_000_000_000_000.0, cost_model=None, corporate_actions=None):
    """Reuse the tested core broker/portfolio/CA mechanics, never fake closes."""
    if provider._used:
        raise ValueError("provider already used; construct fresh state per replay")
    costs = CostModel.load_defaults() if cost_model is None else cost_model
    if costs.lot_size != provider.lot_size:
        raise ValueError("provider and broker lot sizes differ")
    provider._used = True
    engine = BacktestEngine(bars, initial_capital, costs, corporate_actions=corporate_actions)
    engine.broker = _ObservingBroker(costs, provider)
    return engine.run(provider)
