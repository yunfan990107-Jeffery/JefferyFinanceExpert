"""Causal B1 setup/confirmation signals. No outcome labels or position sizing."""
from __future__ import annotations

import numpy as np
import pandas as pd


SIGNALS = ('legacy_v2', 'preparation', 'wave_preparation',
           'preparation_confirm', 'wave_confirm', 'wave_b2')


def confirmation_signals(frame, setup, calendar, *, mode='normal'):
    if mode not in ('normal', 'b2'):
        raise ValueError('unknown confirmation mode')
    work = frame.reset_index(drop=True)
    mask = np.asarray(setup, dtype=bool)
    if len(mask) != len(work):
        raise ValueError('setup length mismatch')
    dates = pd.to_datetime(work.trade_date).dt.date
    sessions = pd.DatetimeIndex(calendar)
    if sessions.has_duplicates or not sessions.is_monotonic_increasing:
        raise ValueError('invalid market calendar')
    mapping = {day.date(): i for i, day in enumerate(sessions)}
    ordinal = np.array([mapping[d] for d in dates])
    if len(ordinal) > 1 and (np.diff(ordinal) <= 0).any():
        raise ValueError('duplicate/unordered stock dates')
    hits = np.zeros(len(work), dtype=bool)
    anchors = [None]*len(work)
    ages = np.full(len(work), np.nan)
    age_limit = 3 if mode == 'b2' else 5
    rows = work.to_dict('records')
    anchor = None
    for i, row in enumerate(rows):
        if anchor is not None:
            age = ordinal[i]-ordinal[anchor]
            if age > age_limit:
                anchor = None
            elif (row['continuous_low'] < rows[anchor]['continuous_low']
                  or row['continuous_close'] <= row['yellow_line']
                  or row['white_line'] <= row['yellow_line']):
                anchor = None
            elif age > 0:
                if mode == 'normal':
                    trigger = (row['continuous_close'] > rows[anchor]['continuous_high']
                        and row['continuous_close'] > row['ma5']
                        and row['volume_shares'] > row['prior_volume5']
                        and 0 < row['daily_return'] <= .05)
                else:
                    body = abs(row['continuous_close']-row['continuous_open'])
                    upper = row['continuous_high']-max(row['continuous_close'],row['continuous_open'])
                    lower = min(row['continuous_close'],row['continuous_open'])-row['continuous_low']
                    trigger = (row['j_value'] < 55 and row['daily_return'] >= .04
                        and row['volume_shares'] > row['prior_volume5']*1.5
                        and upper < (body+lower)*.5)
                if trigger and bool(row['is_entry_eligible']):
                    hits[i], anchors[i], ages[i] = True, dates.iloc[anchor], age
                    anchor = None
        if anchor is None and mask[i] and not hits[i]:
            anchor = i
    return pd.DataFrame(dict(hit=hits, setup_date=anchors, setup_age=ages))


def wave_structure(frame, positions):
    """Past-only trough/peak search. Values are descriptive, not future pivots."""
    work = frame.reset_index(drop=True)
    close, high, low, vol = (work[col].to_numpy(float) for col in
        ('continuous_close','continuous_high','continuous_low','volume_shares'))
    previous = np.r_[np.nan, close[:-1]]
    up, down = close > previous, close < previous
    distribution = work.s1_signal.fillna(False).to_numpy(bool)
    columns = ('impulse_gain_pct','impulse_days','up_down_volume_ratio','up_day_advantage',
               'pullback_days','retracement_ratio','pullback_volume_ratio')
    data = {name: np.full(len(work),np.nan) for name in columns}
    hit = np.zeros(len(work),dtype=bool)
    start_dates, peak_dates = [None]*len(work), [None]*len(work)
    dates = pd.to_datetime(work.trade_date).dt.date
    for t in positions:
        left, right = max(0,t-15), t-2
        if right < left:
            continue
        peak = left+int(np.flatnonzero(high[left:right+1] == np.max(high[left:right+1]))[-1])
        age = t-peak
        if not 2 <= age <= 10 or peak < 1:
            continue
        lo = max(0,peak-20)
        start = lo+int(np.argmin(low[lo:peak]))
        span = high[peak]-low[start]
        if span <= 0 or low[start] <= 0:
            continue
        impulse = slice(start,peak+1)
        pullback = vol[peak+1:t+1]
        upv = vol[impulse][up[impulse]]
        downv = vol[impulse][down[impulse]]
        ratio = float(upv.sum()/downv.sum()) if downv.sum() > 0 else np.nan
        vr = float(pullback.mean()/upv.mean()) if len(upv) and upv.mean()>0 else np.nan
        gain = (high[peak]/low[start]-1)*100
        retrace = (high[peak]-close[t])/span
        advantage = int(up[impulse].sum()-down[impulse].sum())
        half = max(1,len(pullback)//2)
        contracting = len(pullback)>half and pullback[half:].mean()<=pullback[:half].mean()
        for name,value in zip(columns,(gain,peak-start+1,ratio,advantage,age,retrace,vr)):
            data[name][t] = value
        start_dates[t], peak_dates[t] = dates.iloc[start], dates.iloc[peak]
        hit[t] = bool(peak-start+1 >= 5 and 12 <= gain <= 40 and ratio >= 1.2
            and advantage >= 1 and .15 <= retrace <= .50 and vr <= .7 and contracting
            and not distribution[peak+1:t+1].any() and low[peak+1:t+1].min()>low[start]
            and high[peak+1:t+1].max() <= high[peak])
    return pd.DataFrame(dict(wave_hit=hit, wave_start_date=start_dates,
                             wave_peak_date=peak_dates, **data))


def build_features(bars, calendar):
    from core.quant.factors import compute_factor_by_ref
    from core.quant.factors.common import _compute_dual_line
    if bars.empty or bars.ts_code.nunique()!=1 or bars.duplicated(['ts_code','trade_date']).any():
        raise ValueError('one nonempty unique stock required')
    work = bars.sort_values('trade_date').reset_index(drop=True).copy()
    legacy = compute_factor_by_ref('zg.b1.v2',work)
    lines = _compute_dual_line(work,{'white_span':10,'yellow_mas':[14,28,57,114]})
    for field in ('white_line','yellow_line'):
        work[field] = lines[field].to_numpy(float)
    work['j_value'] = legacy.j_value.to_numpy(float)
    work['s1_signal'] = legacy.s1_signal.fillna(False).to_numpy(bool)
    work['observed_history'] = np.arange(1,len(work)+1)
    work['research_eligible'] = work.is_entry_eligible.fillna(False).astype(bool) & work.observed_history.ge(114)
    work['ma5'] = work.continuous_close.rolling(5,min_periods=5).mean()
    work['prior_volume5'] = work.volume_shares.shift(1).rolling(5,min_periods=5).mean()
    work['daily_return'] = work.close/work.pre_close-1
    body = work.close/work.open-1
    small = work.close.gt(work.open) & body.le(.03+1e-12)
    work['legacy_v2'] = work.research_eligible & legacy.entry_hit.fillna(False).astype(bool)
    work['preparation'] = (work.research_eligible & work.white_line.gt(work.yellow_line)
        & work.continuous_close.gt(work.yellow_line) & work.j_value.lt(16)
        & small & work.volume_shares.le(work.prior_volume5*.8)
        & legacy.no_s1_previous_10.fillna(False).astype(bool))
    waves = wave_structure(work,np.flatnonzero(work.preparation))
    for col in waves.columns:
        work[col] = waves[col]
    work['wave_preparation'] = work.preparation & work.wave_hit
    for output,setup,mode in (('preparation_confirm','preparation','normal'),
                              ('wave_confirm','wave_preparation','normal'),
                              ('wave_b2','wave_preparation','b2')):
        result = confirmation_signals(work,work[setup],calendar,mode=mode)
        work[output] = result.hit & work.research_eligible
        work[output+'_setup_date'] = result.setup_date
        work[output+'_setup_age'] = result.setup_age
    return work
