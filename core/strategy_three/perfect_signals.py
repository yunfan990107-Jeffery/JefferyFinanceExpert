"""Twelve explicit conditions and causal proxies for the four teaching shapes.

Engineering windows are registered in PERFECT-B1-PROTOCOL, not fitted labels.
Risk is a disclosed profitability/equity proxy, never a guarantee against fraud.
"""
import numpy as np
import pandas as pd

from core.quant.research.financial_point_in_time import FINANCIAL_SNAPSHOT_SQL


CONDITIONS = ('c01_dual', 'c02_above', 'c03_j', 'c04_return', 'c05_range',
              'c06_bull', 'c07_upper', 'c08_dry', 'c09_n', 'c10_macd',
              'c11_position', 'c12_risk')
NEW_SIGNALS = ('strict12_proxy', 'perfect1', 'perfect2', 'perfect3', 'perfect4', 'perfect_union')
COHORTS = ('strict_four', 'legacy_v2', 'risk_four', *NEW_SIGNALS)


def risk_context(connection):
    frame = connection.execute(f'''SELECT b.ts_code,b.trade_date,
        f.ann_date,f.end_date,f.q_roe,f.debt_to_assets,
        date_diff('day',f.ann_date,b.trade_date) AS financial_age,
        coalesce(f.q_roe>0 AND isfinite(f.q_roe) AND f.debt_to_assets>=0
            AND f.debt_to_assets<100 AND isfinite(f.debt_to_assets)
            AND date_diff('day',f.ann_date,b.trade_date)<=550,false) AS risk_proxy
        FROM bars b ASOF LEFT JOIN {FINANCIAL_SNAPSHOT_SQL} f
            ON b.ts_code=f.ts_code AND b.trade_date>f.ann_date
        ORDER BY b.trade_date,b.ts_code''').df()
    for field in ('trade_date', 'ann_date', 'end_date'):
        frame[field] = pd.to_datetime(frame[field]).dt.date
    if frame.duplicated(['ts_code', 'trade_date']).any():
        raise ValueError('duplicate financial context')
    return frame


def observables(frame):
    work = frame.reset_index(drop=True).copy()
    volume, close = work.volume_shares.astype(float), work.continuous_close.astype(float)
    work['prior_volume5'] = volume.shift(1).rolling(5, min_periods=5).mean()
    work['prior_volume20'] = volume.shift(1).rolling(20, min_periods=20).mean()
    work['prior_min_volume4'] = volume.shift(1).rolling(4, min_periods=4).min()
    work['daily_return'] = work.close / work.pre_close - 1.
    work['return60'] = close / close.shift(60) - 1.
    work['macd_dif'] = close.ewm(span=12, adjust=False).mean() - close.ewm(span=26, adjust=False).mean()
    work['macd_dea'] = work.macd_dif.ewm(span=9, adjust=False).mean()
    return work


def classify_shapes(work, t, peak, start):
    """All slices end at t. Future bars cannot confirm an earlier shape."""
    if min(start, peak - start, t - peak) < 1:
        return (False,) * 4
    price = work.continuous_close.to_numpy(float)
    high, low, volume = (work[c].to_numpy(float) for c in
                         ('continuous_high', 'continuous_low', 'volume_shares'))
    open_price = work.continuous_open.to_numpy(float)
    daily = work.daily_return.to_numpy(float)
    prior5, prior20 = work.prior_volume5.to_numpy(float), work.prior_volume20.to_numpy(float)
    impulse = np.arange(start, peak + 1)
    up = impulse[daily[impulse] > 0]
    up_volume = volume[up].mean() if len(up) else np.nan
    yellow = float(work.yellow_line.iloc[start])
    first = (peak - start + 1 >= 5 and high[peak] / low[start] - 1 >= .10
             and yellow > 0 and abs(low[start] / yellow - 1) <= .05
             and up_volume >= prior5[start] * 1.5
             and volume[peak + 1:t + 1].mean() <= up_volume * .6)
    candidates = [a for a in range(max(0, t - 60), t - 9)
                  if daily[a] <= -.03 and price[a] < open_price[a]
                  and volume[a] >= prior20[a] * 2]
    second = bool(candidates and t >= 9 and
        (high[t - 9:t + 1].max() - low[t - 9:t + 1].min()) / price[t] <= .15
        and volume[t] <= volume[candidates[-1]] * .4)
    candidates = [a for a in range(max(0, t - 40), t - 9)
                  if daily[a] >= .03 and price[a] > open_price[a]
                  and volume[a] >= prior20[a] * 2]
    bodies = price[max(0, t - 19):t + 1] - open_price[max(0, t - 19):t + 1]
    third = bool(candidates and t >= 19 and
        (high[t - 19:t + 1].max() - low[t - 19:t + 1].min()) / price[t] <= .12
        and bodies[bodies > 0].sum() >= -bodies[bodies < 0].sum() * 1.5
        and abs(price[t] / float(work.white_line.iloc[t]) - 1) <= .03
        and volume[t] <= volume[candidates[-1]] * .5)
    candidates = [a for a in range(max(0, t - 30), t - 1)
                  if abs(float(work.close.iloc[a]) - float(work.up_limit.iloc[a])) <= .005 + 1e-12
                  and volume[a] <= prior5[a]]
    fourth = False
    if candidates:
        a = candidates[-1]
        fourth = bool(low[a + 1:t + 1].min() > low[a]
                      and volume[a + 1:t + 1].mean() <= volume[a] * .7)
    return tuple(bool(v) for v in (first, second, third, fourth))


def build_signals(frame, history):
    if frame.empty or frame.ts_code.nunique() != 1:
        raise ValueError('one nonempty stock required')
    current = frame.reset_index(drop=True)
    prior = history.reset_index(drop=True)
    if len(prior) and (prior.ts_code.nunique() != 1 or prior.ts_code.iloc[0] != current.ts_code.iloc[0]
                       or pd.Timestamp(prior.trade_date.iloc[-1]) >= pd.Timestamp(current.trade_date.iloc[0])):
        raise ValueError('history must be same stock and strictly before current')
    work = observables(pd.concat([prior, current], ignore_index=True))
    dates = pd.to_datetime(work.trade_date)
    if dates.duplicated().any() or not dates.is_monotonic_increasing:
        raise ValueError('ordered unique quotes required')
    high, low = work.continuous_high.to_numpy(float), work.continuous_low.to_numpy(float)
    body = (work.continuous_close - work.continuous_open).abs()
    upper = work.continuous_high - work[['continuous_close', 'continuous_open']].max(axis=1)
    cond = pd.DataFrame(dict(
        c01_dual=work.white_line > work.yellow_line,
        c02_above=work.continuous_close > work.yellow_line,
        c03_j=work.j_value < 16,
        c04_return=work.daily_return.between(-.02 - 1e-12, .018 + 1e-12),
        c05_range=(work.high - work.low) / work.pre_close <= .04 + 1e-12,
        c06_bull=work.close > work.open,
        c07_upper=upper <= body * 1.5 + 1e-12,
        c08_dry=(work.volume_shares < work.prior_volume5 * .8) |
                (work.volume_shares <= work.prior_min_volume4),
        c09_n=False,
        c10_macd=work.macd_dif > work.macd_dea,
        c11_position=work.return60 < .5,
        c12_risk=(work.risk_proxy.fillna(False).astype(bool) &
                  work.research_eligible.fillna(False).astype(bool) &
                  work.is_tradable.fillna(False).astype(bool) &
                  ~work.is_st_approx.fillna(True).astype(bool))))
    first_eight = cond[list(CONDITIONS[:8])].all(axis=1)
    start_dates, peak_dates = [None] * len(work), [None] * len(work)
    shapes = np.zeros((len(work), 4), dtype=bool)
    # N is only evaluated after the first eight pass. This preserves final
    # truth and the registered sequential funnel, not a global N prevalence.
    for t in np.flatnonzero(first_eight.to_numpy()):
        if t < 3:
            continue
        left, right = max(0, t - 40), t - 2
        peak = left + np.flatnonzero(high[left:right + 1] == np.max(high[left:right + 1]))[-1]
        if not 2 <= t - peak <= 20 or peak == 0:
            continue
        left = max(0, peak - 40)
        start = left + int(np.argmin(low[left:peak]))
        start_dates[t], peak_dates[t] = dates.iloc[start].date(), dates.iloc[peak].date()
        cond.loc[t, 'c09_n'] = bool(low[peak + 1:t + 1].min() > low[start]
                                  and work.continuous_close.iloc[t] < high[peak])
        if cond.loc[t, list(CONDITIONS)].all():
            shapes[t] = classify_shapes(work, t, peak, start)
    result = pd.concat([work[['ts_code', 'trade_date', 'prior_volume5', 'prior_volume20',
        'prior_min_volume4', 'daily_return', 'return60', 'macd_dif', 'macd_dea']], cond], axis=1)
    result['n_start_date'], result['n_peak_date'] = start_dates, peak_dates
    result['strict12_proxy'] = cond[list(CONDITIONS)].all(axis=1)
    for k in range(4):
        result[f'perfect{k + 1}'] = shapes[:, k]
    result['perfect_union'] = shapes.any(axis=1)
    return result.iloc[len(prior):].reset_index(drop=True)
