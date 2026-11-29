"""Explicit v1 ledger migration with rule injection; v1 evidence stays byte-frozen.

Only the registry and rule factory are generalized. Full parity tests and frozen
fixed20/60 event parity guard the copied execution loop, not source rewriting.
"""
from bisect import bisect_left, bisect_right
from copy import copy
from dataclasses import asdict, replace

import numpy as np

from core.quant.contracts import OrderSide, OrderStatus
from core.quant.engine.portfolio import Portfolio
from core.strategy_two.events import StockReplay
from core.strategy_three.exit_rules import ExitRule, POLICIES


class ReplayKernel(StockReplay):
    policies = POLICIES
    rule_factory = ExitRule

    def event_policy(self, signal_date, policy, *, include_trace=False):
        if policy not in self.policies:
            raise ValueError('unregistered policy')
        result = self._dynamic(self.day_index[signal_date], policy)
        fills = result.pop('_fills')
        if include_trace:
            result['fills'] = [asdict(f) for f in fills]
        return result

    def _dynamic(self, signal_i, policy):
        count, entry_i = len(self.calendar), signal_i + 1
        result = dict(ts_code=self.code, signal_date=self.calendar[signal_i], policy=policy,
            horizon=self.policies[policy]['horizon'], exit_mode='b1_dynamic', status='pending_entry',
            reject_reason=None, entry_date=None, exit_date=None, entry_quantity=0, buy_debit_10=0.,
            return_10=np.nan, return_20=np.nan, mark_return_10=np.nan, mark_return_20=np.nan,
            remaining_shares=0, n_fills=0, cash_dividends=0., cash_rights_unpaid=0., ca_approx=False,
            feature_anomaly_recent=False, holding_anomaly=False, unmodeled_action=False, holding_days=0,
            exit_index=None, exit_signal_date=None, final_exit_reason=None, stale_quote_days=0,
            order_rejections=0, stage_completed=0, ledger=[], rights=[], _fills=[])
        if entry_i >= count:
            return result
        signal = self.bars[signal_i]
        quantity = int(self.entry_notional / float(signal['close']) / self.schedule.base.lot_size) * self.schedule.base.lot_size
        portfolio = Portfolio(initial_capital=1_000_000_000.)
        portfolio.on_new_trading_day(self.calendar[entry_i])
        buy = self._order(OrderSide.BUY, signal_i, entry_i, quantity)
        decision = self._fill(buy, self.bars.get(entry_i), portfolio)
        if decision.status != OrderStatus.FILLED:
            result.update(status='rejected', reject_reason=decision.reject_reason.value, return_10=0., return_20=0.)
            return result
        portfolio.apply_fill(decision.fill)
        fills = result['_fills']; fills.append(decision.fill)
        decisions = [buy.signal_date]
        fees = decision.fill.commission + decision.fill.stamp_duty + decision.fill.transfer_fee
        cost_cont = (decision.fill.price + fees / decision.fill.quantity) * float(self.bars[entry_i]['adj_factor'])
        rule = self.rule_factory(policy, signal_low=signal['continuous_low'], cost_cont=cost_cont)
        result.update(entry_date=self.calendar[entry_i], entry_quantity=decision.fill.quantity)
        book = copy(self.book_template); book._entitlements, book.events = {}, []
        pending, pending_i, pending_had_fill, pending_cap = None, None, False, 0
        closed, final_i = False, count - 1
        lot = self.schedule.base.lot_size

        def future_shares():
            return sum(e.stock_shares for e in book._entitlements.values() if not e.stock_accrued)

        def needed(total, target):
            fraction = rule.remaining_fraction
            return total * max(0., fraction - target) / fraction if fraction > 1e-14 else 0.

        for day_i in range(entry_i, count):
            day = self.calendar[day_i]
            if day_i > entry_i:
                portfolio.on_new_trading_day(day)
                book.on_day_start(day, portfolio)
                if pending is not None:
                    position = portfolio.positions[self.code]
                    total = position.total_shares + future_shares()
                    amount = needed(total, pending.target_remaining)
                    qty = min(pending_cap, position.shares)
                    if qty > 0:
                        order = replace(self._order(OrderSide.SELL, signal_i, day_i, qty, True,
                                                   decision_i=pending_i), reason=pending.reason)
                        trade = self._fill(order, self.bars.get(day_i), portfolio)
                        if trade.status == OrderStatus.FILLED:
                            portfolio.apply_fill(trade.fill); fills.append(trade.fill); decisions.append(order.signal_date)
                            pending_had_fill = True
                            pending_cap -= trade.fill.quantity
                            rule.on_fill(trade.fill.quantity, total, pending, complete=False)
                            after = portfolio.positions[self.code].total_shares + future_shares()
                            complete = after == 0 if pending.target_remaining == 0 else needed(after, pending.target_remaining) < lot - 1e-8
                            if complete:
                                rule.stage = max(rule.stage, pending.stage)
                                result['final_exit_reason'] = pending.reason
                                pending, pending_i, pending_had_fill, pending_cap = None, None, False, 0
                        else:
                            result['order_rejections'] += 1
                    elif pending.target_remaining > 0 and amount < lot and not pending_had_fill:
                        pending, pending_i, pending_cap = None, None, 0
            position = portfolio.positions[self.code]
            if day in self.actions_by_record:
                original = book._actions; book._actions = self.actions_by_record[day]
                book.capture_record_date(day, portfolio); book._actions = original
            future_stock = any(e.stock_shares > 0 and not e.stock_listed for e in book._entitlements.values())
            if position.total_shares == 0 and not future_stock:
                closed, final_i = True, day_i
                break
            action = rule.on_close(self.bars.get(day_i), day_i - entry_i + 1)
            if action is not None and (pending is None or action.target_remaining < pending.target_remaining - 1e-12):
                pending, pending_i, pending_had_fill, pending_cap = action, day_i, False, 0
                result['exit_signal_date'] = day
            # Lock orders from observed close shares, never newly listed open shares.
            if pending is not None and pending_cap == 0:
                total = position.total_shares + future_shares()
                amount = needed(total, pending.target_remaining)
                pending_cap = position.shares if pending.target_remaining == 0 else min(position.shares, int((amount + 1e-8) // lot) * lot)
                if pending.target_remaining > 0:
                    pending_cap = pending_cap // lot * lot
                if pending_cap > 0:
                    pending_i = day_i
        dividends = sum(e.cash_amount for e in book._entitlements.values())
        debit, stress_debit, proceeds, stress_proceeds = 0., 0., 0., 0.
        ledger = []
        for fill, decision_day in zip(fills, decisions):
            model = self.stress.at(fill.trade_date)
            raw = float(self.bars[self.day_index[fill.trade_date]]['open'])
            price = model.fill_price(fill.side, raw)
            stress_fee = model.costs(fill.side, price, fill.quantity).total
            fee = fill.commission + fill.stamp_duty + fill.transfer_fee
            if fill.side == OrderSide.BUY:
                debit += fill.quantity * fill.price + fee
                stress_debit += fill.quantity * price + stress_fee
            else:
                proceeds += fill.quantity * fill.price - fee
                stress_proceeds += fill.quantity * price - stress_fee
            ledger.append(dict(side=fill.side.value, trade_date=fill.trade_date, signal_date=decision_day,
                quantity=fill.quantity, price=fill.price, raw_price=raw, commission=fill.commission,
                stamp_duty=fill.stamp_duty, transfer_fee=fill.transfer_fee, reason=fill.reason))
        position = portfolio.positions[self.code]
        remaining = position.total_shares + future_shares()
        quote_i = self.quote_indices[bisect_right(self.quote_indices, final_i) - 1]
        mark = remaining * float(self.bars[quote_i]['close'])
        pnl, pnl20 = proceeds + dividends - debit, stress_proceeds + dividends - stress_debit

        def overlaps(days, start, end):
            return bisect_left(days, start) < bisect_right(days, end)

        rights = [dict(record_date=e.action.record_date, ex_date=e.action.ex_date, list_date=e.action.list_date,
            pay_date=e.action.pay_date, base_shares=e.base_shares, cash=e.cash_amount, stock=e.stock_shares)
            for e in book._entitlements.values()]
        result.update(status='closed' if closed else ('open_delisted' if self.delist_date is not None and self.delist_date <= self.calendar[-1] else 'open'),
            exit_date=self.calendar[final_i] if closed else None, exit_index=final_i if closed else None,
            buy_debit_10=debit, return_10=pnl / debit if closed else np.nan, return_20=pnl20 / stress_debit if closed else np.nan,
            mark_return_10=(pnl + mark) / debit, mark_return_20=(pnl20 + mark) / stress_debit,
            remaining_shares=remaining, n_fills=len(fills), cash_dividends=dividends,
            cash_rights_unpaid=sum(e.cash_amount for e in book._entitlements.values() if not e.cash_settled),
            ca_approx=dividends > 0 or bool(set(book._entitlements) & self.ca_approx),
            feature_anomaly_recent=overlaps(self.discrepancy_days, max(0, signal_i - 114), signal_i),
            holding_anomaly=overlaps(self.discrepancy_days, entry_i + 1, final_i),
            unmodeled_action=overlaps(self.unmodeled_days, entry_i + 1, final_i),
            holding_days=final_i - entry_i + 1, stale_quote_days=final_i - quote_i, stage_completed=rule.stage,
            ledger=ledger, rights=rights)
        return result
