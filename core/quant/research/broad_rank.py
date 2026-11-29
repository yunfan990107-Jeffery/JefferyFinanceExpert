"""Fast hypothesis screening. Proxy labels are NOT executable portfolio P&L."""
from __future__ import annotations
import numpy as np
import pandas as pd
from core.quant.research.signal_quality_model import fit_ridge


def rank_scores(frame,feature,direction,weight):
    pct=(frame[feature]*direction).groupby(frame.trade_date).rank(pct=True).fillna(.5)
    return (1-weight)*frame.rank_score+weight*pct


def purged_train(frame,test_start):
    return frame.loc[pd.to_datetime(frame.trade_date).lt(test_start)
                     & pd.to_datetime(frame.label_date).lt(test_start)&frame.label.notna()].copy()


def forward_labels(bars,keys,calendar,holding=20):
    """One independent forward path per candidate, no future entry filtering.

    Exit is the first tradable open at/after the scheduled observation. Suspended
    or limit-down exit opens defer. Cash dividends and exact fees not modelled;
    output is solely a screening price-return label with a 40bp cost proxy.
    """
    tomorrow=dict(zip(calendar[:-1],calendar[1:])); rows=[]
    keyset=set(map(tuple,keys[['ts_code','trade_date']].to_numpy()))
    for code,p in bars.sort_values(['ts_code','trade_date']).groupby('ts_code',sort=False):
        p=p.reset_index(drop=True)
        adjusted_open=p.open.to_numpy()*p.continuous_close.to_numpy()/p.close.to_numpy()
        dates=p.trade_date.to_list()
        buy=(p.is_entry_eligible & ~p.is_suspended & p.open.lt(p.up_limit-1e-8)&p.open.gt(0)&p.volume_shares.gt(0)).to_numpy()
        sell=(p.is_tradable & ~p.is_suspended & p.open.gt(p.down_limit+1e-8)&p.open.gt(0)&p.volume_shares.gt(0)).to_numpy()
        for i,day in enumerate(dates):
            if (code,day) not in keyset: continue
            row=dict(ts_code=code,trade_date=day,label=np.nan,label_date=None,entered=False)
            if day not in tomorrow: rows.append(row); continue
            if i+1>=len(p) or dates[i+1]!=tomorrow[day] or not buy[i+1]:
                row.update(label=0.,label_date=tomorrow[day]); rows.append(row); continue
            row['entered']=True
            j=i+1+holding
            while j<len(p) and not sell[j]: j+=1
            if j<len(p): row.update(label=adjusted_open[j]/adjusted_open[i+1]-1-.004,label_date=dates[j])
            rows.append(row)
    return pd.DataFrame(rows)


def top_metrics(frame,scores):
    top=frame.assign(_score=np.asarray(scores)).sort_values(['trade_date','_score','ts_code'],ascending=[True,False,True])
    if 'entry_hit' in top:
        top=top.loc[top.entry_hit.fillna(False)]
    top=top.groupby('trade_date',sort=False).head(3)
    complete=top.loc[top.label.notna()]
    entered=complete.loc[complete.entered]
    r=entered.label
    return dict(selected=len(top),complete=len(complete),entered=len(entered),
                win_rate=float(r.gt(0).mean()),mean_return=float(r.mean()),
                opportunity_mean=float(complete.label.mean()),q10=float(r.quantile(.1)),
                mean_daily_win=float(entered.assign(win=r.gt(0)).groupby('trade_date').win.mean().mean()))


def rank_catalog(features):
    return [dict(id=f'{f}:{d}:{w}',feature=f,direction=d,weight=w)
            for f in features for d in (-1,1) for w in (.25,.5,1.)]


def screen_rankings(frame,features):
    rows=[]
    for config in [dict(id='baseline'),*rank_catalog(features)]:
        scores=frame.rank_score if config['id']=='baseline' else rank_scores(frame,config['feature'],config['direction'],config['weight'])
        for label,mask in [('full',pd.Series(True,index=frame.index)),
                           ('2016-2020',pd.to_datetime(frame.trade_date).dt.year.le(2020)),
                           ('2021-2024',pd.to_datetime(frame.trade_date).dt.year.between(2021,2024)),
                           ('2025-2026',pd.to_datetime(frame.trade_date).dt.year.ge(2025))]:
            if mask.any(): rows.append(dict(candidate_id=config['id'],period=label,**top_metrics(frame.loc[mask],scores.loc[mask])))
    return pd.DataFrame(rows)


def walk_forward_scores(frame,features,first_year=2021):
    """Past-label-trained direction selection and regularised ensemble weights.

    20-day labels overlap, so folds are whole years and only fully realised
    prior-year labels enter training. Historical reuse still means retrospective.
    Wins use linear ridge scores, NOT calibrated probabilities.
    """
    result=pd.DataFrame({name:frame.rank_score for name in ('wf_single','wf_ensemble','wf_ridge_win','wf_ridge_return')})
    transformed=frame.copy()
    for f in features: transformed[f]=frame.groupby('trade_date')[f].rank(pct=True).fillna(.5)
    configs=rank_catalog(features); audit=[]
    years=pd.to_datetime(frame.trade_date).dt.year
    for year in sorted(years.unique()):
        if year<first_year: continue
        start=pd.Timestamp(f'{year}-01-01'); train=purged_train(transformed,start)
        test=transformed.loc[years.eq(year)]
        if len(train)<100: continue
        ranked=[]
        for cfg in configs:
            score=(1-cfg['weight'])*train.rank_score+cfg['weight']*(train[cfg['feature']] if cfg['direction']>0 else 1-train[cfg['feature']])
            stats=top_metrics(train,score)
            ranked.append((stats['mean_daily_win'],stats['opportunity_mean'],cfg))
        ranked.sort(key=lambda x:(-x[0],-x[1],x[2]['id']))
        chosen=[]
        for _,_,cfg in ranked:
            if any(c['feature']==cfg['feature'] for c in chosen): continue
            if any(abs(train[cfg['feature']].corr(train[c['feature']]))>.8 for c in chosen): continue
            chosen.append(cfg)
            if len(chosen)==5: break
        winner=ranked[0][2]
        def score(cfg): return ((1-cfg['weight'])*test.rank_score+cfg['weight']*(test[cfg['feature']] if cfg['direction']>0 else 1-test[cfg['feature']]))
        result.loc[test.index,'wf_single']=score(winner)
        result.loc[test.index,'wf_ensemble']=sum(score(c) for c in chosen)/len(chosen)
        model_train=train.loc[train.entered].copy()
        model_train['win']=model_train.label.gt(0).astype(float)
        model_train['robust_return']=model_train.label.clip(-.2,.3)
        details={}
        for name,target in [('wf_ridge_win','win'),('wf_ridge_return','robust_return')]:
            model=fit_ridge(model_train,[*features,'rank_score'],target=target,alpha=100.)
            result.loc[test.index,name]=model.predict(test)
            details[name]=dict(zip(model.feature_ids,model.coefficients.tolist()))
        audit.append(dict(test_year=int(year),training_rows=len(train),max_label_date=str(pd.to_datetime(train.label_date).max().date()),
                          selected_single=winner,selected_ensemble=chosen,coefficients=details))
    return result,audit
