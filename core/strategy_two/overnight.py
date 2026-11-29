"""Isolated overnight diagnostics; original first-round engine stays unchanged."""
from bisect import bisect_left, bisect_right
from copy import copy
from dataclasses import asdict, replace

import numpy as np
import pandas as pd

from core.quant.contracts import OrderSide, OrderStatus
from core.quant.engine.portfolio import Portfolio
from core.strategy_two.events import StockReplay

TIMINGS = ("close_open","open_open")
VARIANTS = ("base","volume","price","combined")


def volume_price_features(frame,volume_history=None):
    if frame.empty or frame.ts_code.nunique()!=1 or frame.duplicated(["ts_code","trade_date"]).any():
        raise ValueError("one stock with unique quote dates required")
    work = frame.sort_values("trade_date").reset_index(drop=True).copy()
    history = work if volume_history is None else volume_history.copy()
    if history.ts_code.nunique()!=1 or history.ts_code.iloc[0]!=work.ts_code.iloc[0] or history.trade_date.duplicated().any():
        raise ValueError("volume history identity mismatch")
    history = history.sort_values("trade_date").copy()
    history["trade_date"] = pd.to_datetime(history.trade_date).dt.date
    work["trade_date"] = pd.to_datetime(work.trade_date).dt.date
    volume = history.volume_shares.where(np.isfinite(history.volume_shares) & (history.volume_shares>0))
    previous = volume.rolling(5,min_periods=5).mean().shift(1)
    denominators = dict(zip(history.trade_date,previous))
    ratio = work.volume_shares/work.trade_date.map(denominators)
    clv = (work.close-work.low)/(work.high-work.low).where(work.high>work.low)
    daily = work.close/work.pre_close.where(work.pre_close>0)-1
    result = work[["ts_code","trade_date"]].copy()
    result["volume_ratio5"],result["clv"],result["daily_return"] = ratio,clv,daily
    result["pv_base"] = work.entry_naked.fillna(False).astype(bool)
    result["pv_volume"] = result.pv_base & (ratio>=1.5)
    result["pv_price"] = result.pv_base & (work.close>work.open) & (daily>0) & (daily<=0.03+1e-12) & (clv>=0.75)
    result["pv_combined"] = result.pv_volume & result.pv_price
    return result


class OvernightReplay(StockReplay):
    """Reuse broker/CA state. Close entry is explicitly theoretical, not causal."""

    def label(self,signal_date,*,timing,include_trace=False):
        if timing not in TIMINGS:
            raise ValueError("unknown timing")
        signal_date = pd.Timestamp(signal_date).date()
        if timing=="open_open":
            result = self.event(signal_date,horizon=1,include_trace=include_trace)
        else:
            index = self.day_index[signal_date]
            key = ("theoretical_close",index)
            if key not in self._cache:
                self._cache[key] = self._closing_event(index)
            result = dict(self._cache[key])
            fills = result.pop("_fills")
            if include_trace:
                result["fills"] = [asdict(fill) for fill in fills]
        return dict(result,timing=timing,theoretical=timing=="close_open")

    def selected(self,signal_dates,*,timing):
        events,skips,busy_until = [],0,-1
        for signal in sorted(pd.DatetimeIndex(signal_dates).date):
            index = self.day_index[signal]
            if index<busy_until:
                skips+=1
                continue
            event = self.label(signal,timing=timing)
            events.append(event)
            if event["entry_date"] is not None:
                busy_until = event["exit_index"] if event["exit_index"] is not None else len(self.calendar)
        return events,skips

    def _closing_event(self,entry_i):
        # Separate method instead of changing the audited first-round kernel.
        day = self.calendar[entry_i]
        bar = self.bars[entry_i]
        result = dict(ts_code=self.code,signal_date=day,horizon=1,exit_mode="fixed",status="rejected",
                      reject_reason=None,entry_date=None,exit_date=None,entry_quantity=0,buy_debit_10=0.0,
                      return_10=0.0,return_20=0.0,allocation_return_10=0.0,allocation_return_20=0.0,
                      mark_return_10=np.nan,mark_return_20=np.nan,remaining_shares=0,n_fills=0,
                      cash_dividends=0.0,ca_approx=False,feature_anomaly_recent=False,holding_anomaly=False,
                      unmodeled_action=False,exit_index=None,holding_days=0,stale_quote_days=0,
                      cash_rights_unpaid=0.0,exit_signal_date=None,_fills=[])
        quantity = int(self.entry_notional/float(bar["close"])/self.schedule.base.lot_size)*self.schedule.base.lot_size
        portfolio = Portfolio(initial_capital=1_000_000_000.0)
        portfolio.on_new_trading_day(day)
        order = replace(self._order(OrderSide.BUY,entry_i,entry_i,quantity),price_field="close")
        decision = self._fill(order,bar,portfolio)
        if decision.status!=OrderStatus.FILLED:
            result["reject_reason"] = decision.reject_reason.value
            return result
        portfolio.apply_fill(decision.fill)
        fills = [decision.fill]
        result.update(entry_date=day,entry_quantity=decision.fill.quantity,exit_signal_date=day)
        book = copy(self.book_template)
        book._entitlements,book.events = {},[]
        pending,closed,final_i = None,False,len(self.calendar)-1
        for index in range(entry_i,len(self.calendar)):
            current = self.calendar[index]
            if index>entry_i:
                portfolio.on_new_trading_day(current)
                book.on_day_start(current,portfolio)
                if pending is not None:
                    decision = self._fill(pending,self.bars.get(index),portfolio)
                    if decision.status==OrderStatus.FILLED:
                        portfolio.apply_fill(decision.fill)
                        fills.append(decision.fill)
                        pending = replace(pending,quantity=decision.remaining_quantity,target_date=current) if decision.remaining_quantity else None
            if current in self.actions_by_record:
                original = book._actions
                book._actions = self.actions_by_record[current]
                book.capture_record_date(current,portfolio)
                book._actions = original
            position = portfolio.positions[self.code]
            future_stock = any(e.stock_shares>0 and not e.stock_listed for e in book._entitlements.values())
            if position.total_shares==0 and not future_stock:
                closed,final_i = True,index
                break
            if pending is None and position.shares>0 and index+1<len(self.calendar):
                pending = self._order(OrderSide.SELL,entry_i,index+1,position.shares,True,decision_i=entry_i)
        dividends = sum(e.cash_amount for e in book._entitlements.values())
        debits,proceeds = {10:0.0,20:0.0},{10:0.0,20:0.0}
        for fill in fills:
            is_buy = fill.side==OrderSide.BUY
            raw = float(self.bars[self.day_index[fill.trade_date]]["close" if is_buy else "open"])
            actual_fees = fill.commission+fill.stamp_duty+fill.transfer_fee
            stress = self.stress.at(fill.trade_date)
            stress_price = stress.fill_price(fill.side,raw)
            stress_fees = stress.costs(fill.side,stress_price,fill.quantity).total
            values = {10:(fill.price,actual_fees),20:(stress_price,stress_fees)}
            for slip,(price,fee) in values.items():
                if is_buy:
                    debits[slip]+=fill.quantity*price+fee
                else:
                    proceeds[slip]+=fill.quantity*price-fee
        position = portfolio.positions[self.code]
        remaining = position.total_shares+sum(e.stock_shares for e in book._entitlements.values() if not e.stock_accrued)
        last_i = self.quote_indices[bisect_right(self.quote_indices,final_i)-1]
        mark = remaining*float(self.bars[last_i]["close"])
        def intersects(days,start,end):
            return bisect_left(days,start)<bisect_right(days,end)
        result.update(status="closed" if closed else ("open_delisted" if self.delist_date is not None and self.delist_date<=self.calendar[-1] else "open"),
                      exit_date=self.calendar[final_i] if closed else None,exit_index=final_i if closed else None,
                      buy_debit_10=debits[10],remaining_shares=remaining,n_fills=len(fills),cash_dividends=dividends,
                      ca_approx=dividends>0 or bool(set(book._entitlements)&self.ca_approx),
                      cash_rights_unpaid=sum(e.cash_amount for e in book._entitlements.values() if not e.cash_settled),
                      feature_anomaly_recent=intersects(self.discrepancy_days,max(0,entry_i-114),entry_i),
                      holding_anomaly=intersects(self.discrepancy_days,entry_i+1,final_i),
                      unmodeled_action=intersects(self.unmodeled_days,entry_i+1,final_i),
                      holding_days=final_i-entry_i+1,stale_quote_days=final_i-last_i,_fills=fills)
        for slip in (10,20):
            pnl = proceeds[slip]+dividends-debits[slip]
            result[f"return_{slip}"] = pnl/debits[slip] if closed else np.nan
            result[f"allocation_return_{slip}"] = pnl/self.entry_notional if closed else np.nan
            result[f"mark_return_{slip}"] = (pnl+mark)/debits[slip]
        return result
