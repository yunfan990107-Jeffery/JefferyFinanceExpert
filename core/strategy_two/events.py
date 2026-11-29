"""Single-stock event ledger using the existing broker/portfolio/CA mechanics.

Only advance active events, not a pandas market/account on every empty day.
Control events use the same method, with forced signal dates frozen upstream.
This module computes labels; it must not construct the input universe.
"""
from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import defaultdict
from copy import copy
from dataclasses import asdict, replace

import numpy as np
import pandas as pd

from core.quant.contracts import OrderRequest, OrderSide, OrderStatus
from core.quant.engine.broker import Broker
from core.quant.engine.corporate_actions import CorporateActionBook
from core.quant.engine.costs import CostModel
from core.quant.engine.portfolio import Portfolio
from core.strategy_two.costs import HistoricalCostSchedule


class StockReplay:
    def __init__(self, frame: pd.DataFrame, calendar, actions=None, *, entry_notional=100_000.0,
                 cost_model=None, delist_date=None):
        if frame.empty or frame.ts_code.nunique() != 1:
            raise ValueError("event replay requires one stock")
        if frame.duplicated(["ts_code", "trade_date"]).any():
            raise ValueError("duplicate stock/date input")
        self.frame = frame.sort_values("trade_date").reset_index(drop=True).copy()
        self.frame["trade_date"] = pd.to_datetime(self.frame.trade_date).dt.date
        self.code = str(self.frame.ts_code.iloc[0])
        self.calendar = sorted(set(calendar))
        self.day_index = {day: i for i, day in enumerate(self.calendar)}
        self.bars = {self.day_index[row["trade_date"]]: row for row in self.frame.to_dict(orient="records")}
        self.quote_indices = sorted(self.bars)
        self.entry_notional, self.delist_date = entry_notional, delist_date
        base = CostModel.load_defaults() if cost_model is None else cost_model
        self.schedule = HistoricalCostSchedule(replace(base, slippage_rate=0.001))
        self.stress = HistoricalCostSchedule(replace(base, slippage_rate=0.002))
        self.brokers = {}
        self.book_template = CorporateActionBook(actions)
        self.actions_by_record = defaultdict(list)
        for action in self.book_template._actions:
            self.actions_by_record[action.record_date].append(action)
        self.ca_approx = set()
        if actions is not None and not actions.empty:
            for index, row in actions.reset_index(drop=True).iterrows():
                record = pd.to_datetime(row.record_date).date()
                ex = pd.to_datetime(row.ex_date).date()
                cash = row.get("cash_div")
                gross = row.get("cash_div_tax")
                has_cash = (pd.notna(cash) and cash > 0) or (pd.notna(gross) and gross > 0)
                stock = row.get("stk_div")
                has_stock = pd.notna(stock) and stock > 0
                if (has_cash and (pd.isna(cash) or pd.isna(row.get("pay_date")))) or (has_stock and pd.isna(row.get("div_listdate"))):
                    self.ca_approx.add(f"{row.ts_code}:{record.isoformat()}:{ex.isoformat()}:{index}")
        economic = self.frame.continuous_close.pct_change(fill_method=None)
        reported = self.frame.close / self.frame.pre_close - 1
        self.discrepancy_days = [self.day_index[day] for day in self.frame.loc[(economic-reported).abs()>0.001, "trade_date"]]
        ex_dates = {a.ex_date for a in self.book_template._actions}
        changes = self.frame.adj_factor.pct_change(fill_method=None).abs() > 0.001
        self.unmodeled_days = [self.day_index[day] for day in self.frame.loc[changes, "trade_date"] if day not in ex_dates]
        self._cache = {}

    def _fill(self, order, bar, portfolio):
        if bar is None:
            return Broker(self.schedule.base).execute(order, None, portfolio)
        model = self.schedule.at(bar["trade_date"])
        if model not in self.brokers:
            self.brokers[model] = Broker(model)
        return self.brokers[model].execute(order, bar, portfolio)

    def _order(self, side, signal_i, day_i, quantity, persistent=False, decision_i=None):
        return OrderRequest(
            order_id=f"event-{self.code}-{signal_i}-{day_i}-{side}", ts_code=self.code,
            side=side, signal_date=self.calendar[signal_i if decision_i is None else decision_i], target_date=self.calendar[day_i],
            quantity=quantity, persistent=persistent, reason="brick_event", price_field="open",
        )

    def event(self, signal_date, *, horizon=5, exit_mode="fixed", include_trace=False):
        if horizon < 1 or exit_mode not in {"fixed", "first_non_red"}:
            raise ValueError("invalid horizon or exit_mode")
        signal_i = self.day_index[signal_date]
        key = (signal_i, horizon, exit_mode)
        if key not in self._cache:
            self._cache[key] = self._event(signal_i, horizon, exit_mode)
        result = dict(self._cache[key])
        fills = result.pop("_fills")
        if include_trace:
            result["fills"] = [asdict(fill) for fill in fills]
        return result

    def _event(self, signal_i, horizon, exit_mode):
        count = len(self.calendar)
        result = dict(
            ts_code=self.code, signal_date=self.calendar[signal_i], horizon=horizon, exit_mode=exit_mode,
            status="pending_entry", reject_reason=None, entry_date=None, exit_date=None, entry_quantity=0,
            buy_debit_10=0.0, return_10=np.nan, return_20=np.nan, allocation_return_10=np.nan,
            allocation_return_20=np.nan, mark_return_10=np.nan, mark_return_20=np.nan, remaining_shares=0, n_fills=0,
            cash_dividends=0.0, ca_approx=False, feature_anomaly_recent=False,
            holding_anomaly=False, unmodeled_action=False, exit_index=None, holding_days=0,
            stale_quote_days=0, cash_rights_unpaid=0.0,
            exit_signal_date=None, _fills=[],
        )
        if signal_i + 1 >= count:
            return result
        signal_bar = self.bars.get(signal_i)
        if signal_bar is None:
            raise ValueError("signal date has no source quote")
        entry_i = signal_i + 1
        quantity = int(self.entry_notional / float(signal_bar["close"]) / self.schedule.base.lot_size) * self.schedule.base.lot_size
        portfolio = Portfolio(initial_capital=1_000_000_000.0)
        portfolio.on_new_trading_day(self.calendar[entry_i])
        decision = self._fill(self._order(OrderSide.BUY, signal_i, entry_i, quantity), self.bars.get(entry_i), portfolio)
        if decision.status != OrderStatus.FILLED:
            result.update(status="rejected", reject_reason=decision.reject_reason.value,
                          return_10=0.0, return_20=0.0, allocation_return_10=0.0, allocation_return_20=0.0)
            return result
        portfolio.apply_fill(decision.fill)
        fills = [decision.fill]
        result["_fills"] = fills
        result.update(entry_date=self.calendar[entry_i], entry_quantity=decision.fill.quantity)
        # Shallow clone immutable action definitions; all event state is fresh.
        book = copy(self.book_template)
        book._entitlements, book.events = {}, []
        # Record-date lookup avoids rescanning all historical actions each close.
        pending, exit_intent, closed = None, False, False
        final_i = count-1
        for day_i in range(entry_i, count):
            day = self.calendar[day_i]
            if day_i > entry_i:
                portfolio.on_new_trading_day(day)
                book.on_day_start(day, portfolio)
                if pending is not None:
                    decision = self._fill(pending, self.bars.get(day_i), portfolio)
                    if decision.status == OrderStatus.FILLED:
                        portfolio.apply_fill(decision.fill)
                        fills.append(decision.fill)
                        pending = replace(pending,quantity=decision.remaining_quantity,target_date=day) if decision.remaining_quantity else None
            position = portfolio.positions[self.code]
            if day in self.actions_by_record:
                original = book._actions
                book._actions = self.actions_by_record[day]
                book.capture_record_date(day, portfolio)
                book._actions = original
            future_stock = any(e.stock_shares > 0 and not e.stock_listed for e in book._entitlements.values())
            if position.total_shares == 0 and not future_stock:
                closed, final_i = True, day_i
                break
            bar = self.bars.get(day_i)
            color = None if bar is None else bar.get("is_red")
            non_red = color is not None and not pd.isna(color) and not bool(color)
            trigger = day_i-entry_i+1 >= horizon if exit_mode == "fixed" else non_red
            if trigger and not exit_intent:
                result["exit_signal_date"] = day
            exit_intent = exit_intent or trigger
            if exit_intent and pending is None and position.shares > 0 and day_i+1<count:
                pending = self._order(OrderSide.SELL, signal_i, day_i+1, position.shares, True, decision_i=day_i)
        dividends = sum(e.cash_amount for e in book._entitlements.values())
        owed_cash = sum(e.cash_amount for e in book._entitlements.values() if not e.cash_settled)
        debut, stress_debit, proceeds, stress_proceeds = 0.0, 0.0, 0.0, 0.0
        for fill in fills:
            model = self.stress.at(fill.trade_date)
            raw = self.bars[self.day_index[fill.trade_date]]["open"]
            price = model.fill_price(fill.side, float(raw))
            stress_fee = model.costs(fill.side, price, fill.quantity).total
            fee = fill.commission + fill.stamp_duty + fill.transfer_fee
            if fill.side == OrderSide.BUY:
                debut += fill.quantity * fill.price + fee
                stress_debit += fill.quantity * price + stress_fee
            else:
                proceeds += fill.quantity * fill.price - fee
                stress_proceeds += fill.quantity * price - stress_fee
        position = portfolio.positions[self.code]
        future_unaccrued = sum(e.stock_shares for e in book._entitlements.values() if not e.stock_accrued)
        remaining = position.total_shares + future_unaccrued
        last_quote_i = self.quote_indices[bisect_right(self.quote_indices, final_i)-1]
        mark = remaining * float(self.bars[last_quote_i]["close"])
        pnl = proceeds + dividends - debut
        pnl_stress = stress_proceeds + dividends - stress_debit
        def intersects(days, start, end):
            return bisect_left(days, start) < bisect_right(days, end)
        result.update(
            status="closed" if closed else ("open_delisted" if self.delist_date is not None and self.delist_date <= self.calendar[-1] else "open"),
            exit_date=self.calendar[final_i] if closed else None, exit_index=final_i if closed else None,
            buy_debit_10=debut, return_10=pnl/debut if closed else np.nan,
            return_20=pnl_stress/stress_debit if closed else np.nan,
            allocation_return_10=pnl/self.entry_notional if closed else np.nan,
            allocation_return_20=pnl_stress/self.entry_notional if closed else np.nan,
            mark_return_10=(pnl+mark)/debut, mark_return_20=(pnl_stress+mark)/stress_debit,
            remaining_shares=remaining, n_fills=len(fills),
            cash_dividends=dividends, cash_rights_unpaid=owed_cash,
            ca_approx=dividends>0 or bool(set(book._entitlements) & self.ca_approx),
            feature_anomaly_recent=intersects(self.discrepancy_days, max(0,signal_i-114), signal_i),
            holding_anomaly=intersects(self.discrepancy_days, entry_i+1, final_i),
            unmodeled_action=intersects(self.unmodeled_days, entry_i+1, final_i),
            holding_days=final_i-entry_i+1, stale_quote_days=final_i-last_quote_i,
        )
        return result

    def signals(self, entry_field, *, horizon=5, exit_mode="fixed"):
        events, skipped, busy_until = [], 0, -1
        for day in self.frame.loc[self.frame[entry_field].fillna(False), "trade_date"]:
            index = self.day_index[day]
            if index < busy_until:
                skipped += 1
                continue
            event = self.event(day, horizon=horizon, exit_mode=exit_mode)
            events.append(event)
            if event["entry_date"] is not None:
                busy_until = event["exit_index"] if event["exit_index"] is not None else len(self.calendar)
        return events, skipped
