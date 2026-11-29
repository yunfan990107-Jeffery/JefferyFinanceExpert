"""D46 research-only budget matched additions; frozen production rules untouched."""
from collections import deque
from dataclasses import dataclass, replace
from datetime import date
import math
import numpy as np
from core.quant.contracts import OrderSide, Signal
from core.quant.engine.events import entry_order, risk_exit_order
from core.quant.research.strategy_one_d23 import recent_cohort_state
from core.quant.research.strategy_one_optimization import _StrategyOneExitRules

MODES = ('full10', 'half_none', 'half_fixed5', 'half_reclaim', 'half_ma_cross')


def buy_debit(quantity, close, costs):
    price = costs.fill_price(OrderSide.BUY, float(close))
    return price * quantity + costs.costs(OrderSide.BUY, price, quantity).total


def buy_reserve(quantity, close, costs):
    if quantity <= 0:
        return 0.
    return buy_debit(quantity, close, costs) + .002 * quantity * costs.fill_price(OrderSide.BUY, float(close))


def add_quantity(max_notional, cash, close, costs):
    if not all(math.isfinite(x) for x in [max_notional, cash, close]) or close <= 0:
        return 0
    price = costs.fill_price(OrderSide.BUY, float(close))
    quantity = int(max(max_notional, 0.) / price / costs.lot_size) * costs.lot_size
    while quantity > 0 and buy_reserve(quantity, close, costs) > cash + 1e-9:
        quantity -= costs.lot_size
    return quantity


@dataclass
class AddEpisode:
    signal_date: date
    signal_nav: float
    entry_date: date
    first_ordinal: int
    cumulative_buy_cost: float
    observed_cost: float
    peak: float = 0.
    previous_close: float = np.nan
    previous_ma5: float = np.nan
    pullback_seen: bool = False
    attempted: bool = False
    exiting: bool = False
    add_quantity: int = 0
    last_add_fill: date | None = None


class AnchoredExitRules(_StrategyOneExitRules):
    """Adding shares changes last_buy_date, never the original holding clock."""
    def __init__(self, *args, states, **kwargs):
        self.states = states
        super().__init__(*args, **kwargs)

    def _holding_days(self, code, day, position):
        state = self.states.get(code)
        if state is None:
            return super()._holding_days(code, day, position)
        frame = self._bars_by_code[code]
        return int(((frame.trade_date >= state.entry_date) & (frame.trade_date <= day)).sum())


class BudgetedAddExecutor:
    def __init__(self, provider, *, raw, states, mode, strong_dates, costs):
        if mode not in MODES:
            raise ValueError('unknown D46 mode: ' + mode)
        self.provider, self.raw, self.states = provider, raw, states
        self.mode, self.strong_dates, self.costs = mode, strong_dates, costs
        self.recent = deque(maxlen=10)
        self.pending_initial = {}
        self.last_prices = {}
        self.samples, self.requests, self.exposures, self.initial_orders = [], [], [], []

    def _observe(self, day, portfolio, market):
        for code in list(self.states):
            if portfolio.positions[code].total_shares <= 0:
                del self.states[code]
        for code, pos in portfolio.positions.items():
            if pos.total_shares <= 0:
                continue
            bar = market.bar(day, code)
            if bar is None:
                continue
            if code not in self.states:
                if code not in self.pending_initial:
                    raise ValueError('held position has no originating order')
                signal_date, nav = self.pending_initial.pop(code)
                entry = market.bar(pos.last_buy_date, code)
                if entry is None:
                    raise ValueError('actual entry quote missing')
                self.states[code] = AddEpisode(signal_date, nav, pos.last_buy_date, int(entry.ordinal),
                    pos.cost_amount, pos.cost_amount)
            state = self.states[code]
            if pos.last_buy_date == day and day > state.entry_date and state.last_add_fill != day:
                if not state.attempted or pos.locked_shares <= 0:
                    raise ValueError('unexpected repeated initial purchase')
                state.add_quantity += pos.locked_shares
                state.cumulative_buy_cost += pos.cost_amount - state.observed_cost
                state.last_add_fill = day
            state.observed_cost = pos.cost_amount
            adjusted = float(bar.continuous_close)
            state.peak = max(state.peak, adjusted)
            state.pullback_seen |= adjusted <= state.peak * .97

    def __call__(self, day, portfolio, market):
        self.recent.append(day)
        self.last_prices.update(market.close_prices(day, 'close'))
        self._observe(day, portfolio, market)
        equity = portfolio.equity(self.last_prices)
        orders = []
        for order in self.provider(day, portfolio, market):
            if order.side == OrderSide.BUY:
                quantity = order.quantity if self.mode == 'full10' else order.quantity // (2*self.costs.lot_size)*self.costs.lot_size
                if quantity <= 0:
                    continue
                order = replace(order, quantity=quantity)
                self.pending_initial[order.ts_code] = (day, equity)
                self.initial_orders.append(dict(order_id=order.order_id, ts_code=order.ts_code,
                    signal_date=day, signal_nav=equity, quantity=quantity))
            orders.append(order)
            if order.side == OrderSide.SELL and order.ts_code in self.states:
                self.states[order.ts_code].exiting = True
        # Original executor skips positions with ANY locked shares. Restore the
        # close risk check on add days; next open unlocks all new shares legally.
        pending = set(self.raw._pending_exit_shares) | {o.ts_code for o in orders if o.side == OrderSide.SELL}
        for code, state in self.states.items():
            pos = portfolio.positions[code]
            if state.last_add_fill != day or code in pending or pos.shares <= 0:
                continue
            bar = market.bar(day, code)
            reason = self.raw._exit_rules.should_exit(code, day, pos, bar)
            if reason is not None:
                orders.append(risk_exit_order(Signal(code, day, OrderSide.SELL, 0., reason), day, pos.shares, price_field='open'))
                self.raw._pending_exit_shares[code] = pos.shares
                state.exiting = True
                pending.add(code)
        initial_reserve = sum(buy_reserve(o.quantity, self.last_prices[o.ts_code], self.costs)
                              for o in orders if o.side == OrderSide.BUY)
        cash = portfolio.cash - initial_reserve
        cohort = recent_cohort_state(portfolio, market, day, self.recent)
        cohort_risk = cohort.valued_count >= 3 and cohort.aggregate_return is not None and cohort.aggregate_return < 0
        for code, state in sorted(self.states.items()):
            pos = portfolio.positions[code]
            bar = market.bar(day, code)
            if bar is None:
                continue
            age = int(bar.ordinal) - state.first_ordinal + 1
            close, adjusted, ma5 = float(bar.close), float(bar.continuous_close), float(bar.ma5)
            cross = adjusted > ma5 and state.previous_close <= state.previous_ma5
            trigger = ((self.mode == 'half_fixed5' and age == 5)
                or (3 <= age <= 10 and self.mode == 'half_reclaim' and state.pullback_seen and cross)
                or (3 <= age <= 10 and self.mode == 'half_ma_cross' and bool(bar.get('ma_cross', False))))
            status = 'no_trigger'
            quantity = 0
            available = max(cash, 0.)
            remaining = .10*state.signal_nav - state.cumulative_buy_cost
            notional = min(.05*state.signal_nav, remaining, .10*equity - pos.total_shares*close)
            if state.attempted:
                status = 'already_attempted'
            elif code in pending or state.exiting:
                status = 'original_exit'
            elif trigger:
                if day in self.strong_dates or cohort_risk:
                    status = 'market_or_cohort_risk'
                elif not bool(bar.get('is_entry_eligible', False)) or bool(bar.get('is_st_approx', False)) or not bool(bar.get('is_tradable', True)):
                    status = 'not_eligible'
                elif not (close > pos.average_cost and adjusted > ma5):
                    status = 'cost_or_ma5_gate'
                else:
                    quantity = add_quantity(notional, min(available, remaining), close, self.costs)
                    status = 'requested' if quantity else 'budget_below_lot'
            row = dict(ts_code=code, entry_date=state.entry_date, signal_date=state.signal_date,
                trade_date=day, age=age, first_ordinal=state.first_ordinal, signal_nav=state.signal_nav,
                equity=equity, shares=pos.shares, total_shares=pos.total_shares, pending_shares=pos.pending_shares,
                average_cost=pos.average_cost, cost_amount=pos.cost_amount, cumulative_buy_cost=state.cumulative_buy_cost,
                raw_close=close, adjusted_close=adjusted, ma5=ma5, peak=state.peak, pullback_seen=state.pullback_seen,
                prior_close=state.previous_close, prior_ma5=state.previous_ma5, attempted=state.attempted,
                actual_added_quantity=state.add_quantity, trigger=trigger, status=status, quantity=quantity,
                initial_reserve=initial_reserve, cash_available=available, budget_remaining=remaining,
                max_notional=notional, cohort_risk=cohort_risk, strong_only=day in self.strong_dates,
                actual_exposure=pos.total_shares*close/equity if equity else 0.)
            self.samples.append(row)
            if quantity:
                order = entry_order(Signal(code, day, OrderSide.BUY, 0., 'd46_add_'+self.mode), day, quantity, price_field='open')
                orders.append(order)
                self.requests.append(dict(**row, order_id=order.order_id))
                state.attempted = True
                cash -= buy_reserve(quantity, close, self.costs)
            state.previous_close, state.previous_ma5 = adjusted, ma5
        value = portfolio.market_value(self.last_prices)
        self.exposures.append(dict(trade_date=day, equity=equity, market_value=value,
            exposure=value/equity if equity else 0., cost_value=sum(p.cost_amount for p in portfolio.positions.values()),
            initial_reserve=initial_reserve, initial_orders=sum(o.side == OrderSide.BUY and o.reason == 'entry' for o in orders)))
        return orders
