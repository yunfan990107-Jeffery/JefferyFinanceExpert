"""User-defined B2 on frozen strict12 parents; explicitly provisional B3 proxy."""
from datetime import date

import numpy as np
import pandas as pd

B2_CONDITIONS = ('eligible', 'b2_parent', 'b2_white', 'b2_j', 'b2_rise', 'b2_volume', 'b2_shadow')
B3_CONDITIONS = ('eligible', 'b3_parent', 'b3_white', 'b3_above_white', 'b3_breakout', 'b3_volume', 'b3_sector')


def _parents(mask, ordinal):
    positions = np.flatnonzero(mask)
    if not len(positions):
        return np.full(len(mask), -1, dtype=int)
    offset = np.searchsorted(ordinal[positions], ordinal, side='left') - 1
    return np.where(offset >= 0, positions[np.maximum(offset, 0)], -1)


def build_b23(stock, calendar, *, history=None, cutoff=date(2026, 7, 3)):
    if any(str(c).startswith(('return_', 'mark_return_', 'future_', 'label_', 'outcome_')) for c in stock):
        raise ValueError('outcome label forbidden')
    work = stock.reset_index(drop=True).copy()
    if work.empty or work.ts_code.nunique() != 1:
        raise ValueError('one nonempty stock required')
    work['trade_date'] = pd.to_datetime(work.trade_date).dt.date
    days = pd.DatetimeIndex(calendar)
    if days.has_duplicates or not days.is_monotonic_increasing:
        raise ValueError('invalid market calendar')
    mapping = {d.date(): i for i, d in enumerate(days)}
    ordinal = np.array([mapping[d] for d in work.trade_date])
    if (np.diff(ordinal) <= 0).any():
        raise ValueError('duplicate/unordered stock dates')
    high_columns = ['ts_code', 'trade_date', 'continuous_high', 'volume_shares']
    before = work.iloc[:0][high_columns] if history is None else history[high_columns].copy()
    if len(before):
        before['trade_date'] = pd.to_datetime(before.trade_date).dt.date
        if (before.ts_code.nunique() != 1 or before.ts_code.iloc[0] != work.ts_code.iloc[0]
                or not before.trade_date.is_monotonic_increasing or before.trade_date.duplicated().any()
                or before.trade_date.iloc[-1] >= work.trade_date.iloc[0]):
            raise ValueError('invalid warmup history')
    full = pd.concat([before, work[high_columns]], ignore_index=True)
    prior_high = full.continuous_high.shift(1).rolling(20, min_periods=20).max().iloc[len(before):].reset_index(drop=True)
    prior_volume = full.volume_shares.shift(1).iloc[len(before):].reset_index(drop=True)
    result = work[['ts_code', 'trade_date']].copy()
    result['eligible'] = (work.is_entry_eligible & work.is_tradable & work.research_eligible
        & ~work.is_st_approx & work.c12_risk & work.trade_date.le(cutoff)).fillna(False)
    setup = work.strict12_proxy.fillna(False).to_numpy(bool) & work.trade_date.le(cutoff).to_numpy(bool)
    parent = _parents(setup, ordinal)
    valid = parent >= 0
    age = np.where(valid, ordinal - ordinal[np.maximum(parent, 0)], np.nan)
    result['b2_setup_age'] = age
    result['b2_setup_date'] = [work.trade_date.iloc[p] if p >= 0 else None for p in parent]
    result['b2_parent'] = valid & (age >= 1) & (age <= 3)
    result['b2_white'] = work.white_line.gt(work.yellow_line)
    result['b2_j'] = work.j_value.lt(55)
    result['b2_rise'] = work.daily_return.add(1e-9).ge(.04)
    result['b2_volume'] = work.prior_volume5.gt(0) & (work.volume_shares / work.prior_volume5).add(1e-9).ge(1.5)
    span = work.continuous_high - work.continuous_low
    upper = work.continuous_high - work[['continuous_open', 'continuous_close']].max(axis=1)
    ratio = upper / span.replace(0., np.nan)
    result['b2_shadow'] = span.gt(0) & ratio.lt(.5) & ~np.isclose(ratio, .5, atol=1e-12, rtol=0.)
    result['b2_hit'] = result[list(B2_CONDITIONS)].fillna(False).all(axis=1)
    b2_parent = _parents(result.b2_hit.to_numpy(bool), ordinal)
    b2_valid = b2_parent >= 0
    b2_age = np.where(b2_valid, ordinal - ordinal[np.maximum(b2_parent, 0)], np.nan)
    result['b3_b2_age'] = b2_age
    result['b3_b2_date'] = [work.trade_date.iloc[p] if p >= 0 else None for p in b2_parent]
    result['b3_setup_date'] = [result.b2_setup_date.iloc[p] if p >= 0 else None for p in b2_parent]
    result['b3_parent'] = b2_valid & (b2_age >= 1) & (b2_age <= 20)
    result['b3_white'] = work.white_line.gt(work.yellow_line)
    result['b3_above_white'] = work.continuous_close.gt(work.white_line)
    result['prior_high20'] = prior_high
    result['b3_breakout'] = work.continuous_close.gt(prior_high)
    result['b3_volume'] = prior_volume.gt(0) & work.volume_shares.ge(prior_volume * 2.)
    result['b3_sector'] = (work.industry_count.ge(5) & work.industry_mean_return.gt(0)
        & work.industry_up_share.gt(.5)).fillna(False)
    result['b3_hit'] = result[list(B3_CONDITIONS)].fillna(False).all(axis=1)
    result['b3_setup_age'] = [mapping[d] - mapping[s] if pd.notna(s) else np.nan
        for d, s in zip(work.trade_date, result.b3_setup_date)]
    result['setup_price_change_at_signal'] = [
        work.continuous_close.iloc[i] / work.continuous_close.iloc[parent[p]] - 1.
        if p >= 0 else np.nan for i, p in enumerate(b2_parent)]
    return result
