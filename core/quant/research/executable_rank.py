"""Date-balanced, past-realized-episode ranking; scores are not probabilities."""
from __future__ import annotations

import numpy as np
import pandas as pd

from core.quant.research.executable_labels import executable_train


def align_scores(ranked,labels,scores):
    keys=['ts_code','trade_date']
    left=ranked[keys].copy();right=labels[keys].copy()
    left['trade_date']=pd.to_datetime(left.trade_date)
    right['trade_date']=pd.to_datetime(right.trade_date)
    if len(scores)!=len(right):raise ValueError('score/label length mismatch')
    right['score']=np.asarray(scores)
    aligned=left.merge(right,on=keys,validate='one_to_one',sort=False)
    if len(aligned)!=len(left) or aligned.score.isna().any():raise ValueError('missing aligned rank scores')
    return aligned.score.to_numpy()


def date_weighted_ridge(train,test,columns,target,alpha=100.,return_model=False):
    weights=1/train.groupby('trade_date').trade_date.transform('size').to_numpy()
    x=train[columns].to_numpy(dtype=float);y=train[target].to_numpy(dtype=float)
    mean=np.average(x,axis=0,weights=weights)
    scale=np.sqrt(np.average((x-mean)**2,axis=0,weights=weights))
    scale=np.where(scale>1e-8,scale,1.)
    intercept=float(np.average(y,weights=weights))
    z=(x-mean)/scale
    coefficients=np.linalg.solve(z.T@(weights[:,None]*z)+alpha*np.eye(len(columns)),
                                 z.T@(weights*(y-intercept)))
    prediction=((test[columns].to_numpy(dtype=float)-mean)/scale)@coefficients+intercept
    model=dict(columns=columns,mean=mean.tolist(),scale=scale.tolist(),coefficients=coefficients.tolist(),
               intercept=intercept,alpha=alpha)
    return (prediction,model) if return_model else prediction


def walk_forward_executable(frame,features):
    names=[f'{kind}{int(weight*100)}' for kind in ('win','dual','risk') for weight in (.25,.5)]
    scores=pd.DataFrame({name:frame.rank_score for name in names})
    transformed=frame.copy();columns=[*features,'rank_score']
    for column in columns:
        transformed[column]=frame.groupby('trade_date')[column].rank(pct=True).fillna(.5)
    years=pd.to_datetime(frame.trade_date).dt.year;audit=[]
    for year in sorted(years.unique()):
        if year<2021:continue
        train=executable_train(transformed,pd.Timestamp(f'{year}-01-01'))
        test=transformed.loc[years.eq(year)]
        if len(train)<100:raise ValueError('insufficient realized training episodes')
        train['win_target']=train.label_net_return.gt(0).astype(float)
        train['return_target']=train.label_net_return.clip(-.2,.3)
        train['loss_target']=train.label_net_return.clip(-.2,0)
        prediction={};models={}
        for kind in ('win','return','loss'):
            values,models[kind]=date_weighted_ridge(train,test,columns,kind+'_target',return_model=True)
            prediction[kind]=pd.Series(values,index=test.index).groupby(test.trade_date).rank(pct=True)
        composite=dict(win=prediction['win'],dual=(prediction['win']+prediction['return'])/2,
            risk=.4*prediction['win']+.4*prediction['return']+.2*prediction['loss'])
        for kind,values in composite.items():
            for weight in (.25,.5):
                scores.loc[test.index,f'{kind}{int(weight*100)}']=(1-weight)*frame.loc[test.index,'rank_score']+weight*values
        audit.append(dict(test_year=int(year),training_rows=len(train),training_dates=train.trade_date.nunique(),
            max_label_date=str(train.label_date.max().date()),models=models))
    return scores,audit
