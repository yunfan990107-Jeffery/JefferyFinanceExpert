"""Causal state -> executable continuation advantage, research only."""
import numpy as np
import pandas as pd
from core.quant.research.holding_state_exit import FEATURES as BASE, observe, episode_weights
from core.quant.research.entry_aligned_exit import seed_episode, advance_peak
from core.quant.research.executable_exit_paths import mature_episode_ids
from core.quant.research.strategy_one_d40 import SCENARIOS
from core.quant.research.staged_exit import fit_tree, predict_tree
from core.quant.research.strategy_one_optimization import _StrategyOneExitRules
from core.quant.strategy.zg_exit import ExitAction

EXTRA=['upper_shadow','up_volume_fraction10','volume_ratio5','market_breadth60','market_change5']
FEATURES=[*BASE,*EXTRA]
CHECKPOINTS=(3,5,10,20)


def extra_features(bars,market):
    frames=[]
    for _,b in bars.sort_values(['ts_code','trade_date']).groupby('ts_code',sort=False):
        b=b.copy()
        close,high,low=b.continuous_close,b.continuous_high,b.continuous_low
        opened=b.open*close/b.close
        spread=high-low
        shadow=(high-pd.concat([close,opened],axis=1).max(axis=1)).div(spread.where(spread.gt(0))).fillna(0.)
        movement=close.diff()
        vol=b.volume_shares
        up=vol.where(movement.gt(0),0.).rolling(10,min_periods=10).sum()
        down=vol.where(movement.lt(0),0.).rolling(10,min_periods=10).sum()
        fraction=up/(up+down).where((up+down).gt(0))
        fraction=fraction.where((up+down).ne(0),.5)
        frames.append(pd.DataFrame(dict(ts_code=b.ts_code,trade_date=b.trade_date,
            upper_shadow=shadow,up_volume_fraction10=fraction,
            volume_ratio5=vol/vol.rolling(5,min_periods=5).mean().where(lambda x:x.gt(0)))))
    day=market[['trade_date','above_ma60_ratio']].sort_values('trade_date').copy()
    day['market_breadth60']=day.above_ma60_ratio
    day['market_change5']=day.above_ma60_ratio.diff(5)
    return pd.concat(frames,ignore_index=True).merge(day[['trade_date',*EXTRA[3:]]],on='trade_date',
        how='left',validate='many_to_one')


def state_values(state,bar):
    close=float(bar['continuous_close'])
    state['peak']=max(state['peak'],close)
    v=dict(age=int(bar['ordinal'])-state['ordinal']+1,
        current_return=close/state['anchor']-1,peak_return=state['peak']/state['anchor']-1,
        drawdown=close/state['peak']-1,distance5=close/float(bar['ma5'])-1,
        distance20=close/float(bar['ma20'])-1,volatility=-float(bar['low_volatility']),
        momentum=float(bar['momentum_change']))
    v.update({c:float(bar[c]) for c in EXTRA})
    return v


def build_continuation_panel(paths,bars):
    common=mature_episode_ids(paths,pd.Timestamp('2100-01-01'),SCENARIOS)
    mature=paths.groupby('episode_id').maturity_date.max()
    histories={code:g.sort_values('trade_date').reset_index(drop=True) for code,g in bars.groupby('ts_code')}
    rows=[]
    for episode,g in paths.loc[paths.episode_id.isin(common)].groupby('episode_id'):
        g=g.set_index('scenario');future=g.loc['risk7_h40']
        history=histories[future.ts_code]
        entry=pd.Timestamp(future.entry_date)
        causal=history.loc[pd.to_datetime(history.trade_date).ge(entry)]
        first=causal.iloc[0]
        if pd.Timestamp(first.trade_date)!=entry:raise ValueError('entry bar absent')
        for age in CHECKPOINTS:
            if future.age_at_request<age or (future.age_at_request==age and future.exit_reason!='max_holding'):
                continue
            bar=causal.iloc[age-1]
            state=dict(ordinal=int(first.ordinal),anchor=float(first.open*first.continuous_close/first.close),
                       peak=float(causal.iloc[:age].continuous_close.max()))
            v=state_values(state,bar)
            now=g.loc[f'pure_h{age}']
            rows.append(dict(episode_id=episode,ts_code=future.ts_code,entry_date=future.entry_date,
                trade_date=str(pd.Timestamp(bar.trade_date).date()),maturity_date=mature.loc[episode],
                target=(future.economic_return_pct-now.economic_return_pct)/100,
                immediate_return_pct=now.economic_return_pct,continuation_return_pct=future.economic_return_pct,**v))
    return pd.DataFrame(rows)


def training_sample(panel,cutoff):
    final=pd.to_datetime(panel.maturity_date).groupby(panel.episode_id).transform('max')
    mask=final.lt(pd.Timestamp(cutoff))&pd.to_datetime(panel.trade_date).lt(pd.Timestamp(cutoff))
    mask &= np.isfinite(panel[[*FEATURES,'target']].to_numpy(float)).all(axis=1)
    return panel.loc[mask].copy()


def fit_pair(x,y,w,family):
    x,y,w=np.asarray(x,float),np.asarray(y,float),np.asarray(w,float)
    if not np.isfinite(x).all() or not np.isfinite(y).all() or not np.isfinite(w).all() or (w<=0).any():
        raise ValueError('nonfinite training')
    if family=='tree':
        return dict(family=family,mean=fit_tree(x,y,w,depth=2,min_rows=25,min_weight=20),
            risk=fit_tree(x,(y<-.03).astype(float),w,depth=2,min_rows=25,min_weight=20))
    if family!='ridge':raise ValueError('unknown family')
    mean=np.average(x,axis=0,weights=w)
    scale=np.sqrt(np.average((x-mean)**2,axis=0,weights=w));scale=np.where(scale>1e-8,scale,1.)
    z=(x-mean)/scale;matrix=z.T@(w[:,None]*z)+100*np.eye(x.shape[1])
    result=dict(family=family,center=mean.tolist(),scale=scale.tolist())
    for name,target in [('mean',y),('risk',(y<-.03).astype(float))]:
        intercept=float(np.average(target,weights=w))
        coef=np.linalg.solve(matrix,z.T@(w*(target-intercept)))
        result[name]=dict(intercept=intercept,coef=coef.tolist())
    return result


def predict_pair(model,x):
    x=np.asarray(x,float)
    if model['family']=='tree':
        mean,risk=predict_tree(model['mean'],x),predict_tree(model['risk'],x)
    else:
        z=(x-np.array(model['center']))/np.array(model['scale'])
        mean=z@np.array(model['mean']['coef'])+model['mean']['intercept']
        risk=z@np.array(model['risk']['coef'])+model['risk']['intercept']
    return mean,np.clip(risk,0,1)


def annual_models(panel):
    models={};audit=[]
    for year in range(2021,2027):
        train=training_sample(panel,pd.Timestamp(f'{year}-01-01'))
        if train.episode_id.nunique()<100:raise ValueError('insufficient mature training')
        w=episode_weights(train).to_numpy(float)
        models[year]={family:fit_pair(train[FEATURES].to_numpy(float),train.target.to_numpy(float),w,family)
                      for family in ['ridge','tree']}
        audit.append(dict(year=year,rows=len(train),episodes=train.episode_id.nunique(),
            max_maturity_date=str(pd.to_datetime(train.maturity_date).max().date()),
            max_state_date=str(pd.to_datetime(train.trade_date).max().date()),weight_sum=float(w.sum()),
            models=models[year]))
    return models,audit


def continuation_decision(age,mean,risk,joint):
    if age not in CHECKPOINTS:return None
    finite=np.isfinite([mean,risk]).all()
    if age<20:
        return 'continuation_early' if finite and mean<-.01 and (not joint or risk>.5) else None
    return None if finite and mean>=.005 and (not joint or risk<=.5) else 'continuation_rejected'


class ConditionalContinuationRules(_StrategyOneExitRules):
    def __init__(self,*args,models,mode,**kwargs):
        super().__init__(*args,**kwargs)
        self.models,self.mode=models,mode
        self.states,self.samples,self.requests={},[],[]
        self.observation_count=self.alignment_failures=0

    def should_exit(self,code,day,position,bar):
        self._params['max_holding_days']=40 if day.year>=2021 else 20
        original=super().should_exit(code,day,position,bar)
        if original or day.year<2021:return original
        actual_age=self._holding_days(code,day,position)
        if actual_age not in CHECKPOINTS:return None
        state=self.states.get(code)
        if state is None or state['entry_date']!=position.last_buy_date:
            seed_episode(self.states,code,position.last_buy_date,day,self._bars_by_code[code])
            state=self.states[code]
        advance_peak(state,self._bars_by_code[code],int(bar['ordinal']))
        v=state_values(state,bar)
        self.observation_count+=1
        if actual_age!=v['age']:
            self.alignment_failures+=1
            raise ValueError('actual holding clock mismatch')
        family,target=self.mode.split('_')
        model=self.models.get(day.year,{}).get(family)
        vector=np.array([[v[c] for c in FEATURES]])
        mean,risk=(np.nan,np.nan)
        if model is not None and np.isfinite(vector).all():
            predictions=predict_pair(model,vector);mean,risk=float(predictions[0][0]),float(predictions[1][0])
        reason=continuation_decision(v['age'],mean,risk,target=='joint')
        self.samples.append(dict(ts_code=code,entry_date=position.last_buy_date,trade_date=day,
            actual_age=actual_age,anchor=state['anchor'],peak=state['peak'],mean_prediction=mean,
            risk_prediction=risk,decision=reason,**v))
        if reason:
            self.requests.append(dict(ts_code=code,entry_date=position.last_buy_date,trade_date=day,
                reason=reason,fraction=1.,shares=position.shares,mean_prediction=mean,risk_prediction=risk,**v))
        return ExitAction(reason) if reason else None
