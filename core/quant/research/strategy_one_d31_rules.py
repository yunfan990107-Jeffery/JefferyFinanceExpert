"""Causal, research-only D31 ranking, confirmation-add and exit rules."""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, replace
from datetime import date
import math

import numpy as np
import pandas as pd

from core.quant.contracts import OrderSide, Signal
from core.quant.engine.events import entry_order
from core.quant.research.strategy_one_d23 import recent_cohort_state


def build_technical_state(bars: pd.DataFrame) -> pd.DataFrame:
    """Use observation windows and only past/current adjusted prices."""
    columns = ['ts_code', 'trade_date', 'continuous_close', 'continuous_high',
               'continuous_low', 'volume_shares']
    work = bars[columns].sort_values(['ts_code', 'trade_date']).copy()
    if work.duplicated(['ts_code', 'trade_date']).any():
        raise ValueError('duplicate stock date')
    frames = []
    for _, part in work.groupby('ts_code', sort=False):
        part = part.copy()
        close, high, low, vol = (part[c] for c in columns[2:])
        prev = close.shift()
        part['ordinal'] = np.arange(len(part))
        part['ma5'] = close.rolling(5).mean()
        part['ma20'] = close.rolling(20).mean()
        tr = pd.concat([high-low, (high-prev).abs(), (low-prev).abs()], axis=1).max(axis=1)
        part['atr14'] = tr.rolling(14).mean()
        part['prior_low10'] = low.shift().rolling(10).min()
        part['prior_volume5'] = vol.shift().rolling(5).mean()
        dif = close.ewm(span=12, adjust=False).mean() - close.ewm(span=26, adjust=False).mean()
        hist = dif - dif.ewm(span=9, adjust=False).mean()
        part['candle_quality'] = (close-low).div((high-low).where(high.gt(low)))
        part['low_volatility'] = -part.atr14 / close
        part['momentum_change'] = hist.diff() / part.atr14.where(part.atr14.gt(0))
        part['ma_cross'] = part.ma5.gt(part.ma20) & part.ma5.shift().le(part.ma20.shift())
        part['macd_cross'] = hist.gt(0) & hist.shift().le(0)
        part['volume_breakout'] = vol.ge(part.prior_volume5*2) & close.gt(close.shift().rolling(5).max())
        for period in (5, 20):
            below = close.lt(part[f'ma{period}'])
            part[f'below_ma{period}_2'] = below & below.shift(fill_value=False)
        warm = part.ordinal.lt(119)
        part.loc[warm, ['candle_quality', 'low_volatility', 'momentum_change']] = np.nan
        part.loc[warm, ['ma_cross', 'macd_cross', 'volume_breakout']] = False
        frames.append(part)
    return pd.concat(frames, ignore_index=True).drop(columns=columns[2:])


def rank_top_three(frame: pd.DataFrame, state: pd.DataFrame, variant: str) -> pd.DataFrame:
    if frame.duplicated(['ts_code', 'trade_date']).any():
        raise ValueError('duplicate candidate stock date')
    fields = {'candle': 'candle_quality', 'compression': 'low_volatility',
              'momentum': 'momentum_change'}
    if variant not in {'baseline', *fields}:
        raise ValueError(f'unknown rank variant: {variant}')
    out = frame.reset_index(drop=True).copy()
    valid = out.entry_hit.fillna(False).astype(bool)
    if variant != 'baseline':
        field = fields[variant]
        out = out.merge(state[['ts_code', 'trade_date', field]], on=['ts_code', 'trade_date'],
                        how='left', validate='one_to_one')
        pct = out.loc[valid].groupby('trade_date')[field].rank(pct=True)
        out.loc[valid, 'rank_score'] = .6*out.loc[valid, 'rank_score'] + .4*pct.fillna(0)
        out = out.drop(columns=field)
    out = out.sort_values(['trade_date', 'rank_score', 'ts_code'], ascending=[True, False, True])
    ranks = out.loc[out.entry_hit].groupby('trade_date').cumcount() + 1
    out['daily_rank'] = ranks
    out['entry_hit'] = out.entry_hit & out.daily_rank.le(3)
    return out


def add_trigger(row, variant: str) -> bool:
    if variant == 'none':
        return False
    if variant not in {'ma_cross', 'macd_cross', 'volume_breakout'}:
        raise ValueError(f'unknown add variant: {variant}')
    value = row.get(variant, False)
    return bool(value) if pd.notna(value) else False


@dataclass
class EpisodeState:
    signal_date: date
    first_fill_date: date | None = None
    first_ordinal: int | None = None
    peak: float = 0.
    trail_active: bool = False
    trend_confirmed: bool = False
    add_requested: bool = False


class ResearchExitRules:
    def __init__(self, states: dict, variant: str):
        if variant not in {'hold10', 'hold20', 'hold30', 'hold40', 'trend_switch', 'atr_trail', 'channel'}:
            raise ValueError(f'unknown exit variant: {variant}')
        self.states, self.variant = states, variant

    @staticmethod
    def observe(state: EpisodeState, position, bar) -> None:
        adjusted = float(bar['continuous_close'])
        state.peak = max(state.peak, adjusted)
        if float(bar['close']) >= position.average_cost * 1.08:
            state.trail_active = True
        if adjusted > float(bar.get('ma20', np.nan)) and float(bar.get('ma5', np.nan)) > float(bar.get('ma20', np.nan)):
            state.trend_confirmed = True

    def should_exit(self, ts_code, trade_date, position, bar):
        state = self.states[ts_code]
        self.observe(state, position, bar)
        close, cost = float(bar['close']), float(position.average_cost)
        if cost > 0 and close <= cost * .93:
            return 'stop_loss'
        age = int(bar['ordinal']) - state.first_ordinal + 1
        limit = int(self.variant[4:]) if self.variant.startswith('hold') else 60
        if age >= limit:
            return 'max_holding' if self.variant.startswith('hold') else 'safety60'
        if bool(bar.get('is_st_approx', False)):
            return 'st_approx'
        if self.variant == 'trend_switch':
            period = 20 if state.trend_confirmed else 5
            if age >= 2 and bool(bar.get(f'below_ma{period}_2', False)):
                return f'trend_ma{period}'
        if self.variant == 'atr_trail' and state.trail_active:
            atr = float(bar.get('atr14', np.nan))
            if atr > 0 and float(bar['continuous_close']) <= state.peak - 3*atr:
                return 'atr_trail'
        if self.variant == 'channel' and float(bar['continuous_close']) < float(bar.get('prior_low10', np.nan)):
            return 'channel10'
        return None


class ConfirmAddExecutor:
    """Wrap already capped initial orders; additions are existing holdings.

    ``raw`` is the underlying signal executor, whose pending exits survive
    unfilled sell orders. Submitted additions expire after one opening attempt.
    """
    def __init__(self, executor, *, states: dict, raw, variant: str,
                 strong_dates: set, split: bool = True, lot_size: int = 100):
        self.executor, self.states, self.raw = executor, states, raw
        self.variant, self.strong_dates, self.split = variant, strong_dates, split
        self.lot_size = lot_size
        self.recent_dates = deque(maxlen=10)
        self.audit = {'initial_orders': 0, 'add_orders': 0, 'risk_block_days': 0}

    def __call__(self, day, portfolio, market):
        self.recent_dates.append(day)
        for code, state in list(self.states.items()):
            pos = portfolio.positions.get(code)
            if pos is None or pos.total_shares <= 0:
                if day > state.signal_date:
                    del self.states[code]
                continue
            bar = market.bar(day, code)
            if bar is None:
                continue
            if state.first_fill_date is None:
                state.first_fill_date = pos.last_buy_date
                state.first_ordinal = int(bar['ordinal'])
            ResearchExitRules.observe(state, pos, bar)
        orders = []
        for order in self.executor(day, portfolio, market):
            if order.side == OrderSide.BUY and order.reason == 'entry':
                quantity = order.quantity
                if self.split:
                    quantity = quantity // (2*self.lot_size) * self.lot_size
                if quantity <= 0:
                    continue
                self.states[order.ts_code] = EpisodeState(day)
                order = replace(order, quantity=quantity)
                self.audit['initial_orders'] += 1
            orders.append(order)
        if self.variant == 'none':
            return orders
        cohort = recent_cohort_state(portfolio, market, day, self.recent_dates)
        risk = cohort.valued_count >= 3 and cohort.aggregate_return is not None and cohort.aggregate_return < 0
        if day in self.strong_dates or risk:
            self.audit['risk_block_days'] += 1
            return orders
        pending = set(self.raw._pending_exit_shares) | {o.ts_code for o in orders if o.side == OrderSide.SELL}
        prices = market.close_prices(day, 'close')
        equity = portfolio.equity(prices)
        # Conservative signal-close reservation; actual opens still pass broker cash checks.
        cash = portfolio.cash - sum(o.quantity*prices.get(o.ts_code, 0)*1.002
                                    for o in orders if o.side == OrderSide.BUY)
        for code, state in self.states.items():
            if state.first_ordinal is None or state.add_requested or code in pending:
                continue
            pos = portfolio.positions.get(code)
            bar = market.bar(day, code)
            if pos is None or pos.total_shares <= 0 or bar is None or not bool(bar.get('is_entry_eligible', False)):
                continue
            age = int(bar['ordinal']) - state.first_ordinal + 1
            close = float(bar['close'])
            if not (2 <= age <= 10 and math.isfinite(close) and close > pos.average_cost
                    and float(bar['continuous_close']) > float(bar['ma5'])
                    and add_trigger(bar, self.variant)):
                continue
            value = min(equity*.05, equity*.10-pos.total_shares*close, max(cash, 0)/1.002)
            qty = int(max(value, 0)/close/self.lot_size)*self.lot_size
            if qty <= 0:
                continue
            orders.append(entry_order(Signal(code, day, OrderSide.BUY, 0., f'add_{self.variant}'),
                                      day, qty, price_field='open'))
            state.add_requested = True
            self.audit['add_orders'] += 1
            cash -= qty*close*1.002
        return orders
