"""D42 phased forecast gates, independent of any trading-policy search."""
import numpy as np
import pandas as pd
from core.quant.research.expanded_exit_paths import SCENARIOS
from core.quant.research.executable_exit_paths import mature_episode_ids
from core.quant.research.conditional_continuation import (
    FEATURES,CHECKPOINTS,state_values,training_sample,fit_pair,predict_pair)
from core.quant.research.holding_state_exit import episode_weights
from core.quant.research.continuation_review import quality_metrics

PHASES={'startup':(3,5),'mature':(10,20)}


def build_panel(paths,bars):
    if paths.duplicated(['episode_id','scenario']).any():raise ValueError('duplicate paths')
    passed=set(paths.groupby('episode_id').source_parity.all().loc[lambda x:x].index)
    common=mature_episode_ids(paths,pd.Timestamp('2100-01-01'),SCENARIOS)&passed
    final=paths.groupby('episode_id').maturity_date.max()
    histories={code:g.sort_values('trade_date').reset_index(drop=True) for code,g in bars.groupby('ts_code')}
    dates={code:np.array(g.trade_date,dtype='datetime64[D]') for code,g in histories.items()}
    rows=[]
    for episode,group in paths.loc[paths.episode_id.isin(common)].groupby('episode_id'):
        group=group.set_index('scenario');target=group.loc['risk7_h40']
        history=histories[target.ts_code]
        index=int(np.searchsorted(dates[target.ts_code],np.datetime64(target.entry_date,'D')))
        first=history.iloc[index]
        if pd.Timestamp(first.trade_date)!=pd.Timestamp(target.entry_date):raise ValueError('entry absent')
        anchor=float(first.open*first.continuous_close/first.close)
        for age in CHECKPOINTS:
            if target.age_at_request<age or (target.age_at_request==age and target.exit_reason!='max_holding'):continue
            bar=history.iloc[index+age-1]
            state=dict(ordinal=int(first.ordinal),anchor=anchor,peak=float(history.iloc[index:index+age].continuous_close.max()))
            values=state_values(state,bar)
            now=group.loc[f'pure_h{age}']
            rows.append(dict(episode_id=episode,ts_code=target.ts_code,entry_date=target.entry_date,
                trade_date=str(pd.Timestamp(bar.trade_date).date()),maturity_date=final.loc[episode],
                phase='startup' if age in PHASES['startup'] else 'mature',
                target=(target.economic_return_pct-now.economic_return_pct)/100,
                immediate_return_pct=now.economic_return_pct,continuation_return_pct=target.economic_return_pct,**values))
    return pd.DataFrame(rows)


def daily_spreads(frame):
    rows=[]
    for (day,age),group in frame.groupby(['trade_date','age']):
        if len(group)<10:continue
        low,high=group.mean_prediction.quantile([.2,.8])
        if not np.isfinite([low,high]).all() or high<=low:continue
        a=group.loc[group.mean_prediction.ge(high),'target']
        b=group.loc[group.mean_prediction.le(low),'target']
        rows.append(dict(trade_date=day,age=age,spread=a.mean()-b.mean(),high_count=len(a),low_count=len(b)))
    if not rows:return pd.DataFrame(columns=['trade_date','spread','high_count','low_count','age_groups'])
    return pd.DataFrame(rows).groupby('trade_date',as_index=False).agg(
        spread=('spread','mean'),high_count=('high_count','sum'),low_count=('low_count','sum'),age_groups=('age','size'))


def prediction_gate(quality,intervals):
    by_period=intervals.set_index('period').copy()
    for column in ['estimate','lower','holm_p','observed_dates']:
        by_period[column]=pd.to_numeric(by_period[column],errors='coerce')
    checks=dict(risk_better_at_least4years=int(quality.risk_brier.lt(quality.prior_brier).sum())>=4)
    for period in ['full','2021-2024','2025-2026']:
        checks[period+'_positive']=period in by_period.index and bool(by_period.loc[period,'estimate']>0)
    for name,test in [('positive_interval',lambda row:row['lower']>0),
                      ('adjusted_significant',lambda row:row['holm_p']<.05),
                      ('at_least100_dates',lambda row:row['observed_dates']>=100)]:
        checks[name]='full' in by_period.index and bool(test(by_period.loc['full']))
    return dict(passed=bool(all(checks.values())),checks=checks)


def fit_and_predict(panel):
    predictions=[];audits=[];quality=[]
    for phase in PHASES:
        part=panel.loc[panel.phase.eq(phase)]
        for year in range(2021,2027):
            train=training_sample(part,pd.Timestamp(f'{year}-01-01'))
            test=part.loc[pd.to_datetime(part.trade_date).dt.year.eq(year)].copy()
            test=test.loc[np.isfinite(test[FEATURES].to_numpy(float)).all(axis=1)]
            if train.episode_id.nunique()<100:raise ValueError('insufficient phase training')
            weights=episode_weights(train).to_numpy(float)
            prior=float(np.average(train.target.lt(-.03),weights=weights))
            for family in ['ridge','tree']:
                model=fit_pair(train[FEATURES].to_numpy(float),train.target.to_numpy(float),weights,family)
                audits.append(dict(phase=phase,family=family,year=year,rows=len(train),episodes=train.episode_id.nunique(),
                    max_maturity_date=str(pd.to_datetime(train.maturity_date).max().date()),
                    weight_sum=float(weights.sum()),prior_risk=prior,model=model))
                if test.empty:continue
                mean,risk=predict_pair(model,test[FEATURES].to_numpy(float))
                observed=test[['episode_id','trade_date','age','target']].copy()
                observed['candidate_id']=phase+'_'+family;observed['year']=year
                observed['mean_prediction']=mean;observed['risk_prediction']=risk
                predictions.append(observed)
                quality.append(dict(candidate_id=phase+'_'+family,year=year,rows=len(test),episodes=test.episode_id.nunique(),
                    **quality_metrics(test.target.to_numpy(float),mean,risk,episode_weights(test).to_numpy(float),prior)))
    return pd.concat(predictions,ignore_index=True),audits,pd.DataFrame(quality)
