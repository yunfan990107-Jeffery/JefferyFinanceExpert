"""B2 image v1: user's exact price/volume definitions, no B1 prerequisite."""
import numpy as np
import pandas as pd

from core.quant.factors.common import _compute_kdj

CONDITIONS = ('eligible', 'rise4', 'j55', 'previous_j12', 'volume13', 'upper2',
              'volume_balance50', 'bull_max35', 'above_yellow', 'dual_bull')
RAW = ['ts_code', 'trade_date', 'open', 'high', 'low', 'close', 'pre_close', 'volume_shares',
       'continuous_high', 'continuous_low', 'continuous_close']


def image_observations(stock, *, history=None):
    if any(str(c).startswith(('return_', 'mark_return_', 'future_', 'label_', 'outcome_')) for c in stock):
        raise ValueError('outcome label forbidden')
    current = stock.reset_index(drop=True).copy()
    if current.empty or current.ts_code.nunique() != 1:
        raise ValueError('one nonempty stock required')
    current['trade_date'] = pd.to_datetime(current.trade_date).dt.date
    if current.trade_date.duplicated().any() or not current.trade_date.is_monotonic_increasing:
        raise ValueError('unordered current history')
    past = current.iloc[:0][RAW] if history is None else history[RAW].reset_index(drop=True).copy()
    if len(past):
        past['trade_date'] = pd.to_datetime(past.trade_date).dt.date
        if (past.ts_code.nunique() != 1 or past.ts_code.iloc[0] != current.ts_code.iloc[0]
                or past.trade_date.duplicated().any() or not past.trade_date.is_monotonic_increasing
                or past.trade_date.iloc[-1] >= current.trade_date.iloc[0]):
            raise ValueError('invalid warmup history')
    full = pd.concat([past, current[RAW]], ignore_index=True)
    volume = full.volume_shares.astype(float)
    bull, bear = full.close.gt(full.open), full.close.lt(full.open)
    bull50 = volume.where(bull, 0.).rolling(50, min_periods=50).sum()
    bear50 = volume.where(bear, 0.).rolling(50, min_periods=50).sum()
    j = _compute_kdj(full, {'n': 9, 'm1': 3, 'm2': 3}).j_value
    values = pd.DataFrame(dict(previous_volume=volume.shift(1), j_value=j, previous_j=j.shift(1),
        bear_bull_volume50=bear50 / bull50.replace(0., np.nan),
        max_volume35=volume.rolling(35, min_periods=35).max(),
        max_nonbull_volume35=volume.where(~bull, 0.).rolling(35, min_periods=35).max(),
        full_volume50=volume.rolling(50, min_periods=50).count().eq(50)
            & volume.ge(0).astype(int).rolling(50, min_periods=50).sum().eq(50)))
    values = values.iloc[len(past):].reset_index(drop=True)
    for col in values:
        current[col] = values[col]
    return current


def image_conditions(observations):
    o = observations
    result = pd.DataFrame(index=o.index)
    result['eligible'] = (o.is_entry_eligible & o.is_tradable & o.research_eligible & ~o.is_st_approx).fillna(False)
    result['rise4'] = o.pre_close.gt(0) & (o.close / o.pre_close - 1.).ge(.04 - 1e-12)
    result['j55'] = o.j_value.le(55. + 1e-9)
    result['previous_j12'] = o.previous_j.le(12. + 1e-9)
    result['volume13'] = o.previous_volume.gt(0) & (o.volume_shares / o.previous_volume).ge(1.3 - 1e-12)
    result['upper2'] = o.pre_close.gt(0) & ((o.high - o.close) / o.pre_close).le(.02 + 1e-12)
    result['volume_balance50'] = o.full_volume50 & o.bear_bull_volume50.le(.9 + 1e-12)
    result['bull_max35'] = o.max_volume35.gt(o.max_nonbull_volume35)
    result['above_yellow'] = o.continuous_close.gt(o.yellow_line)
    result['dual_bull'] = o.white_line.gt(o.yellow_line)
    result = result.fillna(False).astype(bool)
    result['hit'] = result[list(CONDITIONS)].all(axis=1)
    return result
