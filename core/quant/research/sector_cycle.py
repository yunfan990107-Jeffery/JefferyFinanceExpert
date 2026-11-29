"""Causal completed-week/month sector states and fixed D52 selections."""
import numpy as np
import pandas as pd

POLICIES=('weekly_trend','dual_trend','weekly_volume','weekly_flow','sector_price_rank','sector_flow_rank')
REQUIRED={'index_code','trade_date','daily_return','market_return','amount','volume','amount_share',
    'net_flow','large_flow','matched_amount','flow_coverage','flow_count_coverage'}


def _cycles(g,frequency):
    period=g.trade_date.dt.to_period(frequency)
    x=g.assign(available=period.dt.end_time.dt.normalize())
    grouped=x.groupby('available',sort=True)
    cycle=grouped.agg(close=('index_close','last'),market_close=('market_close','last'),
        amount=('amount','mean'),volume=('volume','mean'),amount_share=('amount_share','mean'),
        net_flow=('net_flow',lambda s:s.sum(min_count=1)),large_flow=('large_flow',lambda s:s.sum(min_count=1)),
        matched_amount=('matched_amount',lambda s:s.sum(min_count=1)))
    valid=grouped.daily_return.apply(lambda s:s.notna().all())&grouped.market_return.apply(lambda s:s.notna().all())
    cycle.loc[~valid,['close','market_close']]=np.nan
    flow_ok=grouped.apply(lambda f:bool(f.flow_coverage.ge(.8).all() and f.flow_count_coverage.ge(.8).all()
        and f[['net_flow','large_flow','matched_amount']].notna().all().all()),include_groups=False)
    cycle.loc[~flow_ok,['net_flow','large_flow','matched_amount']]=np.nan
    # Do not expose the final, still-running calendar period.
    cycle=cycle.loc[cycle.index<=g.trade_date.max()].copy()
    for key in ('ma','dif','hist','relative'):
        cycle[key]=np.nan
    cycle['ready']=False
    segment=cycle.close.isna().cumsum()
    for _,part in cycle.loc[cycle.close.notna()].groupby(segment,sort=False):
        close=part.close;dif=close.ewm(span=12,adjust=False).mean()-close.ewm(span=26,adjust=False).mean()
        cycle.loc[part.index,'ma']=close.rolling(13 if frequency=='W-FRI' else 6).mean()
        cycle.loc[part.index,'dif']=dif
        cycle.loc[part.index,'hist']=dif-dif.ewm(span=9,adjust=False).mean()
        n=13 if frequency=='W-FRI' else 3
        cycle.loc[part.index,'relative']=close.pct_change(n,fill_method=None)-part.market_close.pct_change(n,fill_method=None)
        cycle.loc[part.index,'ready']=np.arange(len(part))>=25
    cycle['ready']=cycle.ready.eq(1)
    cycle['hist_pct']=(cycle['hist']/cycle.close).where(cycle.ready)
    cycle['relative']=cycle.relative.where(cycle.ready)
    cycle['volume_ratio']=cycle.volume/cycle.volume.shift().rolling(4).mean()
    cycle['amount_ratio']=cycle.amount/cycle.amount.shift().rolling(4).mean()
    cycle['share_change4']=cycle.amount_share/cycle.amount_share.shift(4)-1
    cycle['flow4']=cycle.net_flow.rolling(4).sum()/cycle.matched_amount.rolling(4).sum().replace(0,np.nan)
    cycle['large_flow4']=cycle.large_flow.rolling(4).sum()/cycle.matched_amount.rolling(4).sum().replace(0,np.nan)
    return cycle.reset_index()


def build_cycle_panel(daily):
    missing=REQUIRED-set(daily)
    if missing:
        raise ValueError('missing sector inputs: '+str(sorted(missing)))
    data=daily.copy();data['trade_date']=pd.to_datetime(data.trade_date)
    if data.duplicated(['index_code','trade_date']).any():
        raise ValueError('duplicate sector dates')
    if data.empty:
        raise ValueError('empty sector history')
    if ((data.daily_return.dropna()<=-1).any() or (data.market_return.dropna()<=-1).any()):
        raise ValueError('invalid daily return')
    calendar=pd.DatetimeIndex(sorted(data.trade_date.unique()),name='trade_date')
    panels=[]
    for code,g in data.groupby('index_code',sort=True):
        g=g.set_index('trade_date').reindex(calendar).reset_index()
        # Missing observations invalidate their period and reset its EMA warmup;
        # no missing daily return is represented as a tradable flat-period signal.
        g['index_close']=100*(1+g.daily_return.fillna(0)).cumprod()
        g['market_close']=100*(1+g.market_return.fillna(0)).cumprod()
        result=g[['trade_date']].copy()
        for prefix,freq in [('w','W-FRI'),('m','M')]:
            table=_cycles(g,freq).add_prefix(prefix+'_')
            result=pd.merge_asof(result,table,left_on='trade_date',right_on=prefix+'_available',direction='backward')
            result[prefix+'_ready']=result[prefix+'_ready'].eq(True)
        result['index_code']=code
        result['weekly_trend']=result.w_ready & result.w_close.gt(result.w_ma) & result.w_hist.gt(0) & result.w_dif.gt(0)
        result['dual_trend']=result.weekly_trend & result.m_ready & result.m_close.gt(result.m_ma) & result.m_hist.gt(0)
        result['weekly_volume']=result.weekly_trend & result.w_volume_ratio.gt(1) & result.w_amount_ratio.gt(1)
        result['weekly_flow']=result.weekly_trend & result.w_flow4.gt(0) & result.w_large_flow4.gt(0)
        panels.append(result)
    out=pd.concat(panels,ignore_index=True)
    quantities=['w_relative','m_relative','w_hist_pct','w_share_change4','w_flow4']
    ranks=out.groupby('trade_date')[quantities].rank(pct=True)
    out['sector_price_score']=ranks[quantities[:4]].mean(axis=1).where(ranks[quantities[:4]].notna().all(axis=1))
    out['sector_flow_score']=ranks.mean(axis=1).where(ranks.notna().all(axis=1))
    return out.sort_values(['index_code','trade_date']).reset_index(drop=True)


def select_candidates(frame,policy):
    if policy not in ('baseline',*POLICIES):
        raise ValueError('unknown sector policy')
    selected=frame.copy();selected['screen_score']=selected.rank_score
    if policy in ('sector_price_rank','sector_flow_rank'):
        column='sector_price_score' if policy=='sector_price_rank' else 'sector_flow_score'
        selected['screen_score']=.75*selected.rank_score+.25*selected[column].fillna(.5)
    elif policy!='baseline':
        selected=selected.loc[selected[policy].eq(True)].copy()
    return selected.sort_values(['trade_date','screen_score','ts_code'],ascending=[True,False,True]).groupby(
        'trade_date',sort=False).head(3)
