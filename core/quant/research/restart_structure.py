"""D55 causal push/pullback and sector-probe structure; no outcome inputs."""
import numpy as np
import pandas as pd

POLICIES=('relative_strength','pullback','relative_pullback','sector_probe','probe_relative','full')
CONTRASTS=(*POLICIES,'full_vs_structure')


def stock_features(quotes,keys,calendar):
    """Only keyed observations; structures end before the signal day's close."""
    dates=pd.DatetimeIndex(calendar)
    if dates.has_duplicates or not dates.is_monotonic_increasing:
        raise ValueError('invalid stock calendar')
    if quotes.duplicated(['ts_code','trade_date']).any() or keys.duplicated(['ts_code','trade_date']).any():
        raise ValueError('duplicate stock input')
    lookups={c:g for c,g in keys.groupby('ts_code')};rows=[]
    for code,raw in quotes.groupby('ts_code',sort=True):
        selected=lookups.get(code)
        if selected is None:
            continue
        g=raw.assign(trade_date=pd.to_datetime(raw.trade_date)).set_index('trade_date').reindex(dates)
        close=g.continuous_close.to_numpy(float);volume=g.volume_shares.to_numpy(float)
        valid=np.isfinite(close)&(close>0)&np.isfinite(volume)&(volume>0)
        for day in pd.to_datetime(selected.trade_date):
            i=dates.get_indexer([day])[0]
            if i<0:
                raise ValueError('key outside stock calendar')
            ready=i>=61 and bool(valid[i-61:i+1].all())
            row=dict(ts_code=code,trade_date=day,stock_ready=ready,prior_return20=np.nan,
                prior_return60=np.nan,signal_return=np.nan,peak_date=pd.NaT,trough_date=pd.NaT,
                peak_age=np.nan,pullback_days=np.nan,impulse_return=np.nan,pullback_depth=np.nan,
                volume_contraction=np.nan,advance_up_volume=np.nan,advance_down_volume=np.nan,
                previous_above_ma20=False,pullback=False)
            if not ready:
                rows.append(row);continue
            row.update(prior_return20=close[i-1]/close[i-21]-1,
                prior_return60=close[i-1]/close[i-61]-1,signal_return=close[i]/close[i-1]-1)
            # Last equal high, and last equal preceding low, never future troughs.
            prior=close[i-20:i]
            p=i-20+np.flatnonzero(prior==prior.max())[-1]
            previous=close[p-20:p]
            low=p-20+np.flatnonzero(previous==previous.min())[-1]
            row.update(peak_date=dates[p],trough_date=dates[low],peak_age=i-p,
                pullback_days=i-p-1,impulse_return=close[p]/close[low]-1,
                pullback_depth=1-close[i-1]/close[p],
                previous_above_ma20=bool(close[i-1]>close[i-20:i].mean()))
            advance=np.arange(low+1,p+1)
            delta=close[advance]-close[advance-1]
            up=float(volume[advance][delta>0].sum());down=float(volume[advance][delta<0].sum())
            contraction=(volume[p+1:i].mean()/volume[advance].mean() if i>p+1 else np.nan)
            row.update(volume_contraction=contraction,advance_up_volume=up,advance_down_volume=down)
            row['pullback']=bool(3<=i-p<=9 and row['impulse_return']>=.10
                and .03<=row['pullback_depth']<=.12 and contraction<=.8 and up>down
                and row['previous_above_ma20'] and 0<row['signal_return']<=.05)
            rows.append(row)
    if not rows:
        return pd.DataFrame(columns=['ts_code','trade_date'])
    result=pd.DataFrame(rows)
    if len(result)!=len(keys):
        raise ValueError('stock keys missing quote symbol')
    return result.sort_values(['ts_code','trade_date']).reset_index(drop=True)


def sector_context(features):
    """Reconstruct D53 early-probe anchors without reading future labels."""
    if features.duplicated(['index_code','trade_date']).any():
        raise ValueError('duplicate sector context')
    parts=[]
    for code,g in features.sort_values(['index_code','trade_date']).groupby('index_code',sort=True):
        g=g.copy().reset_index(drop=True);g.trade_date=pd.to_datetime(g.trade_date)
        dates=pd.DatetimeIndex(g.trade_date)
        if not np.array_equal(g.ordinal.to_numpy(),np.arange(len(g))):
            raise ValueError('noncontiguous sector ordinal')
        ready=(g.ready120.eq(True)&g.w_ready.eq(True)&g[['price','return20','return60']].notna().all(axis=1)
            &g[['return20','return60']].shift(1).notna().all(axis=1))
        anchors=[];ages=[];last=None;previous=False
        for i,flag in enumerate(g.early_probe.eq(True)):
            if flag and not previous and (last is None or i-last>=60):
                last=i
            anchors.append(dates[last] if last is not None else pd.NaT)
            ages.append(i-last if last is not None else np.nan)
            previous=bool(flag)
        age=np.asarray(ages)
        out=g[['index_code','trade_date']].copy()
        out['sector_ready']=ready
        out['sector_prior20']=g.return20.shift(1)
        out['sector_prior60']=g.return60.shift(1)
        out['anchor_date']=anchors;out['anchor_age']=ages
        out['sector_probe']=(ready&pd.Series(age).between(1,20)&g.price.gt(g.price.rolling(20).mean())
            &g.return20.le(.10)&g.return60.le(.20))
        parts.append(out)
    return pd.concat(parts,ignore_index=True)


def apply_policies(frame):
    out=frame.copy();out['ready']=out.stock_ready.eq(True)&out.sector_ready.eq(True)
    out['relative_strength']=(out.ready&out.prior_return20.gt(out.sector_prior20)
        &out.prior_return60.gt(out.sector_prior60))
    out['pullback']=out.ready&out.pullback.eq(True)
    out['sector_probe']=out.ready&out.sector_probe.eq(True)
    out['relative_pullback']=out.relative_strength&out.pullback
    out['probe_relative']=out.sector_probe&out.relative_strength
    out['phase_aligned']=out.peak_date.ge(out.anchor_date)&out.anchor_date.notna()
    out['full']=out.probe_relative&out.pullback&out.phase_aligned
    return out


def contrast_masks(frame,contrast):
    if contrast not in CONTRASTS:
        raise ValueError('unknown structure contrast')
    policy='full' if contrast=='full_vs_structure' else contrast
    high=frame.ready.eq(True)&frame[policy].eq(True)
    low=frame.ready.eq(True)&frame[policy].eq(False)
    if contrast=='full_vs_structure':
        low=low&frame.relative_pullback.eq(True)
    return high,low


def matched_contrasts(events,minimum_industries=3):
    e=events.copy();e['mean']=e.net_return
    e['win']=e.net_return.gt(0).astype(float).where(e.net_return.notna())
    e['excess']=e.close_excess
    dates=pd.DatetimeIndex(sorted(e.trade_date.unique()),name='trade_date');parts=[]
    for contrast in CONTRASTS:
        high,low=contrast_masks(e,contrast)
        out=pd.DataFrame(index=dates)
        for metric in ('mean','win','excess'):
            for side,mask in [('high',high),('low',low)]:
                industry=e.loc[mask&e.index_code.notna()].groupby(['trade_date','index_code'])[metric].mean()
                grouped=industry.groupby('trade_date')
                out[f'{side}_{metric}']=grouped.mean()
                out[f'{side}_n_{metric}']=grouped.count().reindex(dates).fillna(0).astype(int)
            valid=out[f'high_n_{metric}'].ge(minimum_industries)&out[f'low_n_{metric}'].ge(minimum_industries)
            out[metric]=(out[f'high_{metric}']-out[f'low_{metric}']).where(valid)
        parts.append(out.reset_index().assign(contrast=contrast))
    return pd.concat(parts,ignore_index=True)
