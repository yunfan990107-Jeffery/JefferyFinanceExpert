"""One common event queue with frozen D23 exit/cost semantics, not B1 exits."""
from bisect import bisect_right
from copy import copy
from dataclasses import asdict, replace

import numpy as np
import pandas as pd

from core.quant.contracts import OrderSide, OrderStatus
from core.quant.engine.broker import Broker
from core.quant.engine.costs import CostModel
from core.quant.engine.portfolio import Portfolio
from core.strategy_two.events import StockReplay


class D23EventReplay(StockReplay):
    def __init__(self, stock, calendar, actions=None, *, bp):
        if bp not in (10, 20):
            raise ValueError('unregistered cost scenario')
        super().__init__(stock, calendar, actions)
        self.costs = replace(CostModel.load_defaults(), slippage_rate=bp/10000)
        self.broker = Broker(self.costs)
        self.bp = bp

    def _fill(self, order, bar, portfolio):
        return self.broker.execute(order, bar, portfolio)

    def event(self, signal_date):
        signal_i = self.day_index[signal_date]
        entry_i = signal_i+1
        result = dict(ts_code=self.code, signal_date=signal_date, slippage_bp=self.bp,
            status='pending_entry', reject_reason=None, entry_date=None, exit_date=None,
            entry_quantity=0, exit_index=None, exit_signal_date=None, exit_reason=None,
            buy_debit=0., net_return=np.nan, mark_return=np.nan, remaining_shares=0,
            cash_dividends=0., cash_receivable=0., holding_market_days=0, holding_quote_days=0,
            ca_approx=False, holding_anomaly=False, unmodeled_action=False,
            fills=[], rights=[], sell_rejections=0)
        if entry_i >= len(self.calendar):
            return result
        lot = self.costs.lot_size
        qty = int(self.entry_notional/self.bars[signal_i]['close']/lot)*lot
        portfolio = Portfolio(initial_capital=1e9)
        portfolio.on_new_trading_day(self.calendar[entry_i])
        decision = self._fill(self._order(OrderSide.BUY, signal_i, entry_i, qty), self.bars.get(entry_i), portfolio)
        if decision.status != OrderStatus.FILLED:
            result.update(status='rejected', reject_reason=decision.reject_reason.value)
            return result
        portfolio.apply_fill(decision.fill)
        fills = [decision.fill]
        result.update(entry_date=self.calendar[entry_i], entry_quantity=decision.fill.quantity)
        book = copy(self.book_template)
        book._entitlements, book.events = {}, []
        pending, intent, quote_count = None, False, 0
        final_i, closed = len(self.calendar)-1, False
        for i in range(entry_i, len(self.calendar)):
            day = self.calendar[i]
            if i > entry_i:
                portfolio.on_new_trading_day(day)
                book.on_day_start(day, portfolio)
                if pending is not None:
                    decision = self._fill(pending, self.bars.get(i), portfolio)
                    if decision.status == OrderStatus.FILLED:
                        portfolio.apply_fill(decision.fill)
                        fills.append(decision.fill)
                        pending = replace(pending, quantity=decision.remaining_quantity, target_date=day) if decision.remaining_quantity else None
                    else:
                        result['sell_rejections'] += 1
            if day in self.actions_by_record:
                original = book._actions
                book._actions = self.actions_by_record[day]
                book.capture_record_date(day, portfolio)
                book._actions = original
            position = portfolio.positions[self.code]
            future_stock = any(e.stock_shares > 0 and not e.stock_listed for e in book._entitlements.values())
            if position.total_shares == 0 and not future_stock:
                closed, final_i = True, i
                break
            bar = self.bars.get(i)
            if bar is not None:
                quote_count += 1
                # Frozen service._ExitRules priority and fee-inclusive raw cost.
                reason = ('stop_loss' if position.average_cost > 0 and bar['close'] <= position.average_cost*.93
                          else 'max_holding' if quote_count >= 20
                          else 'st_approx' if bool(bar['is_st_approx']) else None)
                if reason and not intent:
                    result.update(exit_signal_date=day, exit_reason=reason)
                    intent = True
            if intent and pending is None and position.shares > 0 and i+1 < len(self.calendar):
                pending = replace(self._order(OrderSide.SELL, signal_i, i+1, position.shares,
                    True, decision_i=i), reason=result['exit_reason'])
        debit = proceeds = 0.
        for fill in fills:
            fee = fill.commission+fill.stamp_duty+fill.transfer_fee
            if fill.side == OrderSide.BUY:
                debit += fill.quantity*fill.price+fee
            else:
                proceeds += fill.quantity*fill.price-fee
        dividends = sum(e.cash_amount for e in book._entitlements.values())
        future = sum(e.stock_shares for e in book._entitlements.values() if not e.stock_accrued)
        remaining = portfolio.positions[self.code].total_shares+future
        last_quote = self.quote_indices[bisect_right(self.quote_indices, final_i)-1]
        mark = remaining*float(self.bars[last_quote]['close'])
        result.update(status='closed' if closed else 'open', exit_date=self.calendar[final_i] if closed else None,
            exit_index=final_i if closed else None, buy_debit=debit,
            net_return=(proceeds+dividends-debit)/debit if closed else np.nan,
            mark_return=(proceeds+dividends+mark-debit)/debit, remaining_shares=remaining,
            cash_dividends=dividends, cash_receivable=sum(e.cash_amount for e in book._entitlements.values() if not e.cash_settled),
            holding_market_days=final_i-entry_i+1, holding_quote_days=quote_count,
            ca_approx=any(k in self.ca_approx for k in book._entitlements),
            holding_anomaly=any(entry_i < k <= final_i for k in self.discrepancy_days),
            unmodeled_action=any(entry_i <= k <= final_i for k in self.unmodeled_days),
            fills=[asdict(f) for f in fills], rights=[asdict(e) for e in book._entitlements.values()])
        return result


def stock_queue(stock, candidates, calendar, *, bp, actions=None):
    replay = D23EventReplay(stock, calendar, actions, bp=bp)
    rows, dispositions, busy = [], [], -1
    candidates = candidates.sort_values('trade_date')
    if candidates.duplicated(['ts_code', 'trade_date']).any():
        raise ValueError('duplicate event signal')
    for day in candidates.trade_date:
        i = replay.day_index[day]
        state = 'held_skip' if i < busy else 'attempted'
        dispositions.append(dict(ts_code=replay.code, signal_date=day, slippage_bp=bp, disposition=state))
        if state == 'held_skip':
            continue
        event = replay.event(day)
        rows.append(event)
        if event['entry_date'] is not None:
            busy = event['exit_index'] if event['exit_index'] is not None else len(calendar)
    return rows, dispositions
