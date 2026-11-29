"""Cash-universe portfolio adapter; frozen event studies remain untouched.

Daily orchestration is local; fills, statutory fees, T+1 and entitlements reuse
the shared tested primitives. No tomorrow-price resizing or event-ROI scaling.
"""
from dataclasses import asdict, dataclass
from datetime import date
from hashlib import sha256

import numpy as np
import pandas as pd

from core.quant.contracts import OrderRequest, OrderSide, OrderStatus
from core.quant.engine.broker import Broker
from core.quant.engine.corporate_actions import CorporateActionBook
from core.quant.engine.costs import CostModel
from core.quant.engine.portfolio import Portfolio
from core.strategy_two.costs import HistoricalCostSchedule
from core.strategy_three.profit_rules import ProfitRule


def weekly_dates(calendar):
    first = {}
    for day in sorted(calendar):
        first.setdefault(day.isocalendar()[:2], day)
    return set(first.values())


def rank_codes(day, codes):
    return sorted(codes, key=lambda c: sha256(f'20261027|{day}|{c}'.encode()).digest())


def lag_weight(year, target_nav, weekly_nav):
    if year == 2016:
        return .1
    target = [r['exposure'] for r in target_nav if r['trade_date'].year == year - 1]
    weekly = [r['exposure'] for r in weekly_nav if r['trade_date'].year == year - 1]
    if not target or not weekly:
        return .1
    denominator = float(np.mean(weekly))
    return .1 * min(1., float(np.mean(target)) / denominator) if denominator > 0 else .1


@dataclass
class PendingExit:
    action: object
    signal_date: date
    quantity: int = 0
    had_fill: bool = False


@dataclass
class Cycle:
    cycle_id: int
    ts_code: str
    signal_date: date
    entry_date: date
    debit: float
    rule: ProfitRule
    proceeds: float = 0.
    pending: PendingExit | None = None
    rights: set | None = None
    exit_reason: str | None = None


class CalendarAccount:
    def __init__(self, calendar, mode, *, initial_capital=1_000_000.,
                 slippage=.001, actions=None, weight=.1, max_positions=10,
                 cutoff=date(2026, 7, 3)):
        if mode not in ('weekly', 'strict_four', 'strict_plus_v2'):
            raise ValueError('unregistered entry mode')
        self.calendar = list(calendar)
        if self.calendar != sorted(set(self.calendar)):
            raise ValueError('calendar must be unique and ordered')
        self.index = {d: i for i, d in enumerate(calendar)}
        self.weeks = weekly_dates(calendar)
        self.mode, self.weight, self.max_positions, self.cutoff = mode, weight, max_positions, cutoff
        self.portfolio = Portfolio(initial_capital)
        self.schedule = HistoricalCostSchedule(CostModel(slippage_rate=slippage))
        self.book = CorporateActionBook(actions)
        self.records = {}
        for action in self.book._actions:
            self.records.setdefault(action.record_date, []).append(action)
        self.cycles, self.pending_buys, self.last_prices = {}, [], {}
        self.nav, self.orders, self.decisions, self.fills = [], [], [], []
        self.closed, self.holdings, self.census, self.weights = [], [], [], []
        self.serial, self.cycle_serial = 0, 0

    def _future_stock(self, cycle):
        return sum(self.book._entitlements[key].stock_shares for key in cycle.rights
                   if not self.book._entitlements[key].stock_accrued)

    def _total(self, cycle):
        return self.portfolio.positions[cycle.ts_code].total_shares + self._future_stock(cycle)

    def _needed(self, cycle, target):
        fraction = cycle.rule.remaining_fraction
        return self._total(cycle) * max(0., fraction - target) / fraction if fraction > 1e-14 else 0.

    def _order(self, code, day, side, quantity, reason):
        self.serial += 1
        i = self.index[day]
        if i + 1 == len(self.calendar):
            return None
        order = OrderRequest(order_id=f'calendar-{self.serial}', ts_code=code,
            side=side, signal_date=day, target_date=self.calendar[i + 1],
            quantity=int(quantity), persistent=side == OrderSide.SELL,
            reason=reason, price_field='open')
        self.orders.append(self._serialize(order))
        return order

    @staticmethod
    def _serialize(item):
        row = asdict(item)
        if 'side' in row:
            row['side'] = row['side'].value
        return row

    def _execute(self, order, day, bars):
        bar = bars.loc[order.ts_code] if order.ts_code in bars.index else None
        decision = Broker(self.schedule.at(day)).execute(order, bar, self.portfolio)
        self.decisions.append(dict(order_id=order.order_id, trade_date=day,
            status=decision.status.value,
            reject_reason=decision.reject_reason.value if decision.reject_reason else None,
            remaining_quantity=decision.remaining_quantity))
        if decision.status != OrderStatus.FILLED:
            return None
        fill = decision.fill
        self.portfolio.apply_fill(fill)
        row = self._serialize(fill)
        row['signal_date'] = order.signal_date
        self.fills.append(row)
        return fill

    def _sell_open(self, day, bars):
        for cycle in self.cycles.values():
            pending = cycle.pending
            if pending is None or pending.quantity <= 0:
                continue
            position = self.portfolio.positions[cycle.ts_code]
            quantity = min(pending.quantity, position.shares)
            if quantity <= 0:
                continue
            # The saved close order is never enlarged by newly listed shares.
            order = OrderRequest(order_id=pending.order_id, ts_code=cycle.ts_code,
                side=OrderSide.SELL, signal_date=pending.signal_date,
                target_date=day, quantity=quantity, persistent=True,
                reason=pending.action.reason, price_field='open')
            total_before = self._total(cycle)
            fill = self._execute(order, day, bars)
            if fill is None:
                continue
            cycle.proceeds += fill.price * fill.quantity - fill.commission - fill.stamp_duty - fill.transfer_fee
            pending.quantity -= fill.quantity
            pending.had_fill = True
            cycle.rule.on_fill(fill.quantity, total_before, pending.action, complete=False)
            complete = (self._total(cycle) == 0 if pending.action.target_remaining == 0
                        else self._needed(cycle, pending.action.target_remaining) < 100 - 1e-8)
            if complete:
                cycle.rule.stage = max(cycle.rule.stage, pending.action.stage)
                cycle.exit_reason = pending.action.reason
                cycle.pending = None

    def _buy_open(self, day, bars):
        for order in self.pending_buys:
            fill = self._execute(order, day, bars)
            if fill is None:
                continue
            fees = fill.commission + fill.stamp_duty + fill.transfer_fee
            factor = float(bars.loc[fill.ts_code, 'adj_factor'])
            self.cycle_serial += 1
            self.cycles[fill.ts_code] = Cycle(self.cycle_serial, fill.ts_code,
                order.signal_date, day, fill.price * fill.quantity + fees,
                ProfitRule('pure_flight60', signal_low=0.,
                           cost_cont=(fill.price + fees / fill.quantity) * factor), rights=set())
        self.pending_buys = []

    def cycle_row(self, cycle, day, closed=False):
        cash = sum(self.book._entitlements[k].cash_amount for k in cycle.rights)
        total = self._total(cycle)
        mark = total * self.last_prices.get(cycle.ts_code, 0.)
        return dict(cycle_id=cycle.cycle_id, ts_code=cycle.ts_code,
            signal_date=cycle.signal_date, entry_date=cycle.entry_date,
            exit_date=day if closed else None, debit=cycle.debit, proceeds=cycle.proceeds,
            cash_dividends=cash, remaining_shares=total, mark=mark,
            net_return=(cycle.proceeds + cash + mark) / cycle.debit - 1.,
            status='closed' if closed else 'open', exit_reason=cycle.exit_reason,
            stage=cycle.rule.stage)

    def step(self, day, bars):
        if not bars.index.is_unique:
            raise ValueError('duplicate daily quotes')
        i = self.index[day]
        if len(self.nav) != i:
            raise ValueError('account must receive every calendar day exactly once')
        self.portfolio.on_new_trading_day(day)
        self.book.on_day_start(day, self.portfolio)
        self._sell_open(day, bars)
        self._buy_open(day, bars)
        self.book._actions = self.records.get(day, [])
        before = set(self.book._entitlements)
        self.book.capture_record_date(day, self.portfolio)
        for key in set(self.book._entitlements) - before:
            self.cycles[self.book._entitlements[key].action.ts_code].rights.add(key)

        # Only currently held prices need to be cached; missing/halted quotes
        # retain last valid raw close, never silently mark at zero.
        for code in self.cycles:
            if code in bars.index:
                price = float(bars.loc[code, 'close'])
                if np.isfinite(price) and price > 0:
                    self.last_prices[code] = price
        for code, cycle in list(self.cycles.items()):
            if self._total(cycle) == 0:
                self.closed.append(self.cycle_row(cycle, day, closed=True))
                del self.cycles[code]
                continue
            bar = bars.loc[code] if code in bars.index else None
            held = i - self.index[cycle.entry_date] + 1
            action = cycle.rule.on_close(bar, held)
            pending = cycle.pending
            if action is not None and (pending is None or
                    action.target_remaining < pending.action.target_remaining - 1e-12):
                pending = cycle.pending = PendingExit(action, day)
            if pending is not None and pending.quantity == 0:
                position = self.portfolio.positions[code]
                qty = (position.shares if pending.action.target_remaining == 0 else
                       min(position.shares, int((self._needed(cycle, pending.action.target_remaining) + 1e-8) // 100) * 100))
                if pending.action.target_remaining > 0:
                    qty = qty // 100 * 100
                if qty > 0:
                    order = self._order(code, day, OrderSide.SELL, qty, pending.action.reason)
                    if order is not None:
                        pending.quantity, pending.signal_date = qty, day
                        pending.order_id = order.order_id

        equity = self.portfolio.equity(self.last_prices)
        value = self.portfolio.market_value(self.last_prices)
        self.nav.append(dict(trade_date=day, cash=self.portfolio.cash,
            cash_receivable=self.portfolio.cash_receivable, market_value=value,
            equity=equity, exposure=value / equity, positions=len(self.cycles)))
        for code, cycle in self.cycles.items():
            p = self.portfolio.positions[code]
            self.holdings.append(dict(trade_date=day, ts_code=code,
                shares=p.shares, pending_shares=p.pending_shares,
                unaccrued_stock=self._future_stock(cycle), price=self.last_prices.get(code),
                cycle_id=cycle.cycle_id))
        if i + 1 == len(self.calendar) or day > self.cutoff:
            return
        if self.mode == 'weekly' and day not in self.weeks:
            return
        mask = bars.cash_hit & bars.is_entry_eligible & bars.is_tradable
        if self.mode == 'strict_four':
            mask &= bars.strict_four
        elif self.mode == 'strict_plus_v2':
            mask &= bars.strict_four & bars.legacy_v2
        candidates = rank_codes(day, bars.index[mask])
        cash, slots, submitted = self.portfolio.cash, self.max_positions - len(self.cycles), 0
        model = self.schedule.at(day)
        for code in candidates:
            if code in self.cycles or slots <= 0:
                continue
            close = float(bars.loc[code, 'close'])
            price = model.fill_price(OrderSide.BUY, close) * 1.002
            qty = int(min(equity * self.weight / close, cash / price) // 100) * 100
            while qty > 0:
                reserve = qty * price + model.costs(OrderSide.BUY, price, qty).total
                if reserve <= cash + 1e-9:
                    break
                qty -= 100
            if qty <= 0:
                continue
            order = self._order(code, day, OrderSide.BUY, qty, self.mode)
            self.pending_buys.append(order)
            cash -= reserve
            slots -= 1
            submitted += 1
        self.census.append(dict(trade_date=day, candidates=len(candidates),
            submitted=submitted, free_slots=self.max_positions - len(self.cycles),
            cash_before=self.portfolio.cash, reserved=self.portfolio.cash - cash,
            weight=self.weight))
