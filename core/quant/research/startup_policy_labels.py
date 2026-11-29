"""D44 policy-aligned executable labels and frozen annual small models."""
import numpy as np
import pandas as pd
from core.quant.research.startup_attribution import JOINT,training_rows
from core.quant.research.conditional_continuation import fit_pair,predict_pair
from core.quant.research.holding_state_exit import episode_weights
from core.quant.research.continuation_review import quality_metrics

REQUIRED=['pure_h3','pure_h5','risk7_h20']


def build_labels(panel,paths):
    if paths.duplicated(['episode_id','scenario']).any():raise ValueError('duplicate paths')
    selected=paths.loc[paths.scenario.isin(REQUIRED)].copy()
    valid=selected.groupby('episode_id').agg(count=('scenario','size'),complete=('status',lambda x:x.eq('complete').all()),
        maturity=('maturity_date','max'))
    ids=set(valid.index[valid['count'].eq(3)&valid.complete&valid.maturity.notna()])
    source=selected.set_index(['episode_id','scenario'])
    rows=[]
    for row in panel.loc[panel.episode_id.isin(ids)].to_dict('records'):
        future=source.loc[(row['episode_id'],'risk7_h20')]
        age=int(row['age'])
        if future.age_at_request<age or (future.age_at_request==age and future.exit_reason!='max_holding'):continue
        immediate=source.loc[(row['episode_id'],f'pure_h{age}')]
        row.update(target=(future.economic_return_pct-immediate.economic_return_pct)/100,
            maturity_date=valid.loc[row['episode_id'],'maturity'],
            immediate_return_pct=immediate.economic_return_pct,continuation_return_pct=future.economic_return_pct)
        rows.append(row)
    return pd.DataFrame(rows,columns=list(dict.fromkeys([*panel.columns,'target','maturity_date',
        'immediate_return_pct','continuation_return_pct'])))


def weighted_quantile(values,weights,q):
    values,weights=np.asarray(values,float),np.asarray(weights,float)
    if not 0<=q<=1 or len(values)==0 or not np.isfinite(values).all() or not np.isfinite(weights).all() or (weights<=0).any():
        raise ValueError('invalid weighted quantile')
    order=np.argsort(values,kind='stable')
    return float(values[order][min(np.searchsorted(np.cumsum(weights[order]),q*weights.sum()),len(values)-1)])


def fit_logistic(x,y,weights):
    x,y,weights=np.asarray(x,float),np.asarray(y,float),np.asarray(weights,float)
    if not np.isfinite(x).all() or not np.isfinite(y).all() or not np.isfinite(weights).all():raise ValueError('nonfinite logistic')
    center=np.average(x,axis=0,weights=weights)
    scale=np.sqrt(np.average((x-center)**2,axis=0,weights=weights));scale=np.where(scale>1e-8,scale,1.)
    z=np.column_stack([np.ones(len(x)),(x-center)/scale])
    prior=np.clip(np.average(y,weights=weights),1e-8,1-1e-8)
    coef=np.r_[np.log(prior/(1-prior)),np.zeros(x.shape[1])]
    penalty=np.diag([0.,*([100.]*x.shape[1])])
    for iteration in range(100):
        prob=1/(1+np.exp(-np.clip(z@coef,-40,40)))
        hessian=z.T@((weights*prob*(1-prob))[:,None]*z)+penalty
        step=np.linalg.solve(hessian,z.T@(weights*(prob-y))+penalty@coef)
        coef-=step
        if np.max(np.abs(step))<1e-9:break
    else:raise ValueError('logistic failed to converge')
    return dict(center=center.tolist(),scale=scale.tolist(),coef=coef.tolist(),iterations=iteration+1)


def predict_logistic(model,x):
    z=np.column_stack([np.ones(len(x)),(np.asarray(x,float)-model['center'])/model['scale']])
    return 1/(1+np.exp(-np.clip(z@model['coef'],-40,40)))


def annual_models(panel):
    models,audits,predictions,quality={ } ,[],[],[]
    finite=np.isfinite(panel[[*JOINT,'target']].to_numpy(float)).all(axis=1)
    for year in range(2021,2027):
        train=training_rows(panel,f'{year}-01-01',JOINT)
        test=panel.loc[finite&pd.to_datetime(panel.trade_date).dt.year.eq(year)]
        if train.episode_id.nunique()<100:raise ValueError('insufficient annual training')
        weights=episode_weights(train).to_numpy(float)
        x=train[JOINT].to_numpy(float);y=train.target.to_numpy(float)
        model=fit_pair(x,y,weights,'ridge')
        _,train_risk=predict_pair(model,x)
        threshold=weighted_quantile(train_risk,weights,.8)
        logistic=fit_logistic(x,(y<-.03).astype(float),weights)
        models[year]=dict(model=model,threshold=threshold)
        audits.append(dict(year=year,rows=len(train),episodes=train.episode_id.nunique(),
            weight_sum=float(weights.sum()),max_maturity_date=str(pd.to_datetime(train.maturity_date).max().date()),
            max_state_date=str(pd.to_datetime(train.trade_date).max().date()),threshold=threshold,model=model,logistic=logistic))
        if test.empty:continue
        mean,risk=predict_pair(model,test[JOINT].to_numpy(float))
        output=test[['episode_id','ts_code','entry_date','trade_date','age','target']].copy()
        output['year']=year;output['mean_prediction']=mean;output['risk_prediction']=risk;output['threshold']=threshold
        output['logistic_prediction']=predict_logistic(logistic,test[JOINT].to_numpy(float));predictions.append(output)
        prior=float(np.average(y<-.03,weights=weights));tw=episode_weights(test).to_numpy(float)
        for name,prob in [('ridge',risk),('logistic',output.logistic_prediction.to_numpy(float))]:
            quality.append(dict(year=year,family=name,rows=len(test),
                **quality_metrics(test.target.to_numpy(float),mean,prob,tw,prior)))
    return models,audits,pd.concat(predictions,ignore_index=True),pd.DataFrame(quality)
