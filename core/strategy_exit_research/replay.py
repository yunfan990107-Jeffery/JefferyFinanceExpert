"""Frozen-entry replay using the production broker and corporate-action book."""
from dataclasses import asdict
import math

import pandas as pd

from core.quant.contracts import OrderRequest, OrderSide
from core.quant.engine.corporate_actions import CorporateActionBook
from core.quant.research.executable_exit_paths import FixedEntryPath
from core.quant.research.expanded_exit_paths import _label
from core.quant.research.startup_risk_policy import RiskPolicyEngine
from core.strategy_exit_research.policy import State, decide


class EpisodeEngine(RiskPolicyEngine):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, cancelled=set(), **kwargs)
        self.pending_sells = set()

    def _process_orders(self, orders, day, portfolio, result):
        self.pending_sells.difference_update(o.order_id for o in orders if o.side == OrderSide.SELL)
        remaining = super()._process_orders(orders, day, portfolio, result)
        self.pending_sells.update(o.order_id for o in remaining if o.side == OrderSide.SELL)
        return remaining


class PolicyPath(FixedEntryPath):
    def __init__(self, entry, bars, mode, engine, relative):
        super().__init__(entry, bars, 20, True)
        self.mode, self.engine, self.relative = mode, engine, relative
        self.peak = -math.inf
        self.unit_cost = math.nan
        self.prior = []
        previous = bars.loc[bars.trade_date.lt(entry.entry_date), 'atr14']
        self.atr = float(previous.iloc[-1]) if len(previous) else math.nan
        self.extended = self.handled = False
        self.full_reason = self.trim_id = self.intervention = self.intervention_day = None
        self.observations = []

    def __call__(self, day, portfolio, market):
        entry = self.entry
        if day == entry.signal_date:
            return super().__call__(day, portfolio, market)
        position = portfolio.positions.get(entry.ts_code)
        self.record_holdings[day] = position.shares if position else 0
        if position is None or position.shares <= 0:
            return []
        bar = market.bar(day, entry.ts_code)
        if bar is None:
            return []
        age = self.ordinals[day]-self.entry_ordinal+1
        close = float(bar.continuous_close)
        if not math.isfinite(self.unit_cost):
            self.unit_cost = position.average_cost*float(bar.adj_factor)
        self.peak = max(self.peak, close)
        gain = float(bar.close)/position.average_cost-1 if position.average_cost>0 else math.nan
        state = State(age, gain, close, float(bar.ma5), min(self.prior, default=math.nan),
                      self.relative.get(age), self.peak, self.unit_cost, self.atr)
        self.prior.append(close)
        if position.locked_shares > 0:
            return []
        if self.full_reason and self.engine.pending_sells:
            return []
        stop = position.average_cost > 0 and float(bar.close) <= position.average_cost*.93
        st = bool(bar.is_st_approx)
        action = None if self.full_reason or stop or st else decide(
            self.mode, state, extended=self.extended, handled=self.handled)
        self.observations.append(dict(trade_date=day, hard_exit=bool(self.full_reason or stop or st), **asdict(state)))
        reason = self.full_reason or ('stop_loss' if stop else None)
        if reason is None and action == 'extend':
            self.extended = True
            self.intervention, self.intervention_day = action, day
        if reason is None and action in ('early', 'trail'):
            reason = 'd57_'+action
            if action == 'early':
                self.intervention, self.intervention_day = action, day
        if reason is None and age >= (25 if self.extended else 20):
            reason = 'max_holding'
        if reason is None and st:
            reason = 'st_approx'
        if reason is not None:
            self.full_reason = reason
            if self.trim_id:
                self.engine.cancelled.add(self.trim_id)
            return self.sell(day, age, position.shares, reason)
        if action == 'trim':
            self.handled = True
            lot = self.engine.cost_model.lot_size
            quantity = int(position.shares*.25)//lot*lot
            self.intervention, self.intervention_day = ('trim' if quantity else 'below_lot'), day
            if quantity:
                orders = self.sell(day, age, quantity, 'd57_trim')
                self.trim_id = orders[0].order_id
                return orders
        return []

    def sell(self, day, age, shares, reason):
        self.requests.append(dict(trade_date=day, age=age, reason=reason))
        e = self.entry
        return [OrderRequest(e.episode_id+f':sell{len(self.requests)}', e.ts_code, OrderSide.SELL,
            day, day, shares, persistent=True, reason=reason)]


def replay(entry, bars, calendar, actions, costs, mode, relative=None):
    book = CorporateActionBook(actions)
    engine = EpisodeEngine(bars, 1e9, costs, corporate_actions=book)
    days = [d for d in calendar if d >= entry.signal_date]
    engine.market.dates = days.copy()
    provider = PolicyPath(entry, bars, mode, engine, relative or {})

    def compact(day, portfolio, market):
        orders = provider(day, portfolio, market)
        position = portfolio.positions.get(entry.ts_code)
        if position is not None and position.total_shares == 0 and portfolio.cash_receivable == 0:
            owed = [d for a in book._actions if provider.record_holdings.get(a.record_date, 0)>0
                    for d in (a.ex_date, a.pay_date, a.list_date)]
            if not owed or max(owed)<=day:
                del market.dates[market.dates.index(day)+1:]
        return orders

    result = engine.run(compact)
    label = _label(entry, provider, engine, result, 20, True, days[-1])
    buy = result.fills[0]
    debit = buy.price*buy.quantity+buy.commission+buy.stamp_duty+buy.transfer_fee
    label.update(scenario=mode, intervention=provider.intervention,
        intervention_day=provider.intervention_day, buy_debit=debit,
        economic_return_pct=label['economic_net_pnl']/debit*100,
        intervention_filled=any(f.reason.startswith('d57_') for f in result.fills),
        sell_rejects=sum(d.reject_reason is not None for d in result.decisions))
    return label, provider.observations, result
