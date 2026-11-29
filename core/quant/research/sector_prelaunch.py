"""D53 causal anticipation/initial-probe states; existing strength excluded."""
import numpy as np
import pandas as pd

POLICIES=('quiet_accumulation','macd_turn','breadth_turn','flow_lead','early_probe','prelaunch_rank')
RANK_FIELDS=('compression','flow_change10','w_step_pct','m_step_pct','breadth_change5')


def attach_cycle_changes(frame):
    out=frame.copy()
    for prefix in ('w','m'):
        available=prefix+'_available';hist=prefix+'_hist'
        parts=[]
        for code,g in out.groupby('index_code',sort=True):
            source=g.loc[g[available].notna()].sort_values('trade_date')
            if source.groupby(available)[hist].nunique(dropna=False).gt(1).any():
                raise ValueError('inconsistent completed cycle')
            periods=source.drop_duplicates(available).sort_values(available)
            change=periods[hist].diff()
            part=periods[['index_code',available]].copy()
            part[prefix+'_hist_step']=change
            part[prefix+'_hist_step_prev']=change.shift()
            parts.append(part)
        lookup=pd.concat(parts,ignore_index=True)
        out=out.merge(lookup,on=['index_code',available],how='left',validate='many_to_one',sort=False)
    return out


def common_pool(frame):
    returns=frame[['return5','return20','return60','return120']]
    return (frame.ready120.eq(True)&frame.w_ready.eq(True)&frame.weekly_trend.eq(False)
        &returns.notna().all(axis=1)&frame.return5.le(.03)&frame.return20.between(-.15,.05)
        &frame.return60.between(-.30,.10)&frame.return120.le(.20))


def make_flags(frame):
    out=frame.copy();out['common_pool']=common_pool(out)
    below=out.price.lt(out.prior_high20)
    definitions={
        'quiet_accumulation':(['vol20','vol60','width20','up_amount10','flow_change10'],
            out.vol20.lt(.8*out.vol60)&out.width20.le(.08)&out.up_amount10.gt(.55)&out.flow_change10.gt(0)),
        'macd_turn':(['w_hist','w_hist_step','w_hist_step_prev','m_hist_step'],
            out.w_hist.lt(0)&out.w_hist_step.gt(0)&out.w_hist_step_prev.gt(0)&out.m_hist_step.ge(0)&out.m_ready.eq(True)),
        'breadth_turn':(['breadth20','breadth_change5','flow_change10'],
            out.breadth20.le(.5)&out.breadth_change5.ge(.10)&out.flow_change10.gt(0)),
        'flow_lead':(['flow_change10','large_change10','share_ratio5_20'],
            out.return20.le(0)&out.flow_change10.gt(0)&out.large_change10.gt(0)&out.share_ratio5_20.gt(1)),
        'early_probe':(['previous_price','previous_high20','daily_return','amount_ratio20'],
            out.price.gt(out.prior_high20)&out.previous_price.le(out.previous_high20)
            &out.daily_return.gt(0)&out.daily_return.le(.02)&out.amount_ratio20.ge(1.2))}
    for policy,(fields,condition) in definitions.items():
        eligible=out.common_pool & out[fields].notna().all(axis=1)
        if policy!='early_probe':
            eligible=eligible & below
        if policy=='macd_turn':
            eligible=eligible & out.m_ready.eq(True)
        out['eligible_'+policy]=eligible
        out[policy]=eligible & condition
    if 'compression' not in out:
        out['compression']=out.vol20/out.vol60.replace(0,np.nan)
    if 'w_step_pct' not in out:
        out['w_step_pct']=out.w_hist_step/out.w_close
        out['m_step_pct']=out.m_hist_step/out.m_close
    eligible=out.common_pool & below & out.m_ready.eq(True) & out[list(RANK_FIELDS)].notna().all(axis=1)
    rank=out.loc[eligible,list(RANK_FIELDS)].groupby(out.loc[eligible,'trade_date']).rank(pct=True)
    rank['compression']=out.loc[eligible].groupby('trade_date').compression.rank(pct=True,ascending=False)
    score=rank.mean(axis=1)
    percentile=score.groupby(out.loc[eligible,'trade_date']).rank(pct=True)
    count=out.loc[eligible].groupby('trade_date').size()
    out['eligible_prelaunch_rank']=eligible & out.trade_date.map(count).ge(10)
    out['prelaunch_score']=score.reindex(out.index)
    out['prelaunch_rank']=out.eligible_prelaunch_rank & percentile.reindex(out.index).ge(.8)
    return out


def build_features(daily,cycles):
    data=daily.copy()
    if data.duplicated(['index_code','trade_date']).any():
        raise ValueError('duplicate prelaunch input')
    data.trade_date=pd.to_datetime(data.trade_date)
    dates=pd.DatetimeIndex(sorted(data.trade_date.unique()),name='trade_date');rows=[]
    for code,g in data.groupby('index_code',sort=True):
        g=g.set_index('trade_date').reindex(dates).reset_index();g['index_code']=code
        ret=g.daily_return;price=100*(1+ret.fillna(0)).cumprod()
        g['price']=price;g['ordinal']=np.arange(len(g))
        for n in (5,20,60,120):
            g[f'return{n}']=price.pct_change(n,fill_method=None).where(ret.rolling(n).count().eq(n))
        g['ready120']=g.return120.notna()
        g['prior_high20']=price.shift().rolling(20).max()
        g['previous_price']=price.shift();g['previous_high20']=g.prior_high20.shift()
        g['vol20']=ret.rolling(20).std();g['vol60']=ret.rolling(60).std()
        g['width20']=(price.rolling(20).max()-price.rolling(20).min())/price.rolling(20).mean()
        valid=(g.flow_coverage.ge(.8)&g.flow_count_coverage.ge(.8)&g.matched_amount.gt(0))
        denominator=g.matched_amount.where(valid).rolling(10).sum()
        net=g.net_flow.where(valid).rolling(10).sum()/denominator
        large=g.large_flow.where(valid).rolling(10).sum()/denominator
        g['flow_level10']=net;g['flow_change10']=net-net.shift(10)
        g['large_change10']=large-large.shift(10)
        up=g.amount.where(ret.gt(0),0.)
        g['up_amount10']=(up.rolling(10).sum()/g.amount.rolling(10).sum()).where(ret.rolling(10).count().eq(10))
        g['share_ratio5_20']=g.amount_share.rolling(5).mean()/g.amount_share.rolling(20).mean()
        g['amount_ratio20']=g.amount/g.amount.shift().rolling(20).mean()
        g['breadth_change5']=g.breadth20.diff(5)
        rows.append(g)
    frame=pd.concat(rows,ignore_index=True)
    keys=['index_code','trade_date','w_ready','m_ready','weekly_trend','w_available','m_available','w_hist','m_hist','w_close','m_close']
    frame=frame.merge(attach_cycle_changes(cycles[keys]),on=['index_code','trade_date'],how='left',validate='one_to_one')
    return make_flags(frame).sort_values(['index_code','trade_date']).reset_index(drop=True)


def extract_events(frame,policies=POLICIES,cooldown=60):
    rows=[]
    for policy in policies:
        for code,g in frame.sort_values(['index_code','trade_date']).groupby('index_code',sort=True):
            flags=g[policy].eq(True);rising=flags & ~flags.shift(fill_value=False)
            last=None
            for x in g.loc[rising].itertuples():
                if last is None or int(x.ordinal)-last>=cooldown:
                    rows.append(dict(index_code=code,trade_date=x.trade_date,ordinal=int(x.ordinal),policy=policy,
                        kind='initial_probe' if policy=='early_probe' else 'anticipation'))
                    last=int(x.ordinal)
    return pd.DataFrame(rows,columns=['index_code','trade_date','ordinal','policy','kind'])
