"""D45 causal stock-level signal history with fixed pooled shrinkage."""
import numpy as np
import pandas as pd


def _prior_totals(events,days):
    events=events.sort_values(['maturity_date','episode_id'])
    dates=pd.to_datetime(events.maturity_date).to_numpy(dtype='datetime64[ns]')
    index=np.searchsorted(dates,np.asarray(days,dtype='datetime64[ns]'),side='left')
    returns=events.economic_return_pct.to_numpy(float)/100
    win=np.r_[0.,np.cumsum(returns>0)];total=np.r_[0.,np.cumsum(returns)]
    return index,win[index],total[index]


def history_features(candidates,events):
    if events.episode_id.duplicated().any():raise ValueError('duplicate history episode')
    valid=events.loc[events.status.eq('complete')].copy()
    valid['maturity_date']=pd.to_datetime(valid.maturity_date)
    if valid.maturity_date.isna().any() or not np.isfinite(valid.economic_return_pct).all():raise ValueError('invalid mature history')
    result=candidates.copy()
    count,wins,total=_prior_totals(valid,pd.to_datetime(result.trade_date))
    result['pool_n']=count
    prior_win=np.divide(wins,count,out=np.full(len(count),.5),where=count>0)
    prior_mean=np.divide(total,count,out=np.zeros(len(count)),where=count>0)
    result['stock_n']=0
    result['history_win']=prior_win;result['history_mean']=prior_mean
    by_code={code:g for code,g in valid.groupby('ts_code')}
    for code,group in result.groupby('ts_code'):
        history=by_code.get(code,valid.iloc[:0])
        n,w,r=_prior_totals(history,pd.to_datetime(group.trade_date))
        result.loc[group.index,'stock_n']=n
        result.loc[group.index,'history_win']=(w+20*result.loc[group.index,'history_win'].to_numpy())/(n+20)
        result.loc[group.index,'history_mean']=(r+20*result.loc[group.index,'history_mean'].to_numpy())/(n+20)
    return result


def reliability_scores(frame):
    scores=pd.DataFrame(index=frame.index)
    after=pd.to_datetime(frame.trade_date).dt.year.ge(2021)
    for source,name in [('history_win','history_win20'),('history_mean','history_mean20')]:
        rank=frame.groupby('trade_date')[source].rank(method='average',pct=True)
        scores[name]=(.8*frame.rank_score+.2*rank).where(after,frame.rank_score)
    return scores
