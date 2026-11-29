"""Episode-purged holding-state models; research only, not production exits."""
import numpy as np
import pandas as pd
from core.quant.research.strategy_one_optimization import _StrategyOneExitRules

FEATURES=['age','current_return','peak_return','drawdown','distance5','distance20','volatility','momentum']


def training_rows(frame,cutoff):
    cutoff=pd.Timestamp(cutoff)
    final=frame.groupby('episode_id').label_date.transform('max')
    return frame.loc[pd.to_datetime(final).lt(cutoff)&pd.to_datetime(frame.trade_date).lt(cutoff)&frame.target.notna()].copy()


def episode_weights(frame):
    return 1/frame.groupby('episode_id').episode_id.transform('size')


def observe(states,code,entry_date,ordinal,close,anchor):
    old=states.get(code)
    if old is None or old['entry_date']!=entry_date:
        old=dict(entry_date=entry_date,ordinal=ordinal,anchor=anchor,peak=close)
        states[code]=old
    old['peak']=max(old['peak'],close)
    return dict(age=ordinal-old['ordinal']+1,current_return=close/old['anchor']-1,
                peak_return=old['peak']/old['anchor']-1,drawdown=close/old['peak']-1)


def fit_models(panel):
    models={};audit=[]
    for year in range(2021,2027):
        train=training_rows(panel,pd.Timestamp(f'{year}-01-01')).dropna(subset=FEATURES)
        if train.episode_id.nunique()<100:raise ValueError('insufficient closed training episodes')
        x=train[FEATURES].to_numpy(float);y=train.target.clip(-.2,.3).to_numpy(float)
        w=episode_weights(train).to_numpy(float)
        mean=np.average(x,axis=0,weights=w)
        scale=np.sqrt(np.average((x-mean)**2,axis=0,weights=w));scale=np.where(scale>1e-8,scale,1.)
        z=(x-mean)/scale;intercept=float(np.average(y,weights=w))
        coef=np.linalg.solve(z.T@(w[:,None]*z)+100*np.eye(len(FEATURES)),z.T@(w*(y-intercept)))
        models[year]=dict(mean=mean.tolist(),scale=scale.tolist(),coef=coef.tolist(),intercept=intercept)
        audit.append(dict(year=year,rows=len(train),episodes=train.episode_id.nunique(),
            max_label_date=str(pd.to_datetime(train.label_date).max().date()),model=models[year]))
    return models,audit


class HoldingStateExitRules(_StrategyOneExitRules):
    def __init__(self,*args,models,threshold,**kwargs):
        super().__init__(*args,**kwargs)
        self.models,self.threshold=models,threshold
        self.states={};self.trigger_count=0

    def should_exit(self,ts_code,trade_date,position,bar):
        original=super().should_exit(ts_code,trade_date,position,bar)
        if original:return original
        close=float(bar['continuous_close'])
        anchor=float(bar['open'])*close/float(bar['close'])
        values=observe(self.states,ts_code,position.last_buy_date,int(bar['ordinal']),close,anchor)
        values.update(distance5=close/float(bar['ma5'])-1,distance20=close/float(bar['ma20'])-1,
            volatility=-float(bar['low_volatility']),momentum=float(bar['momentum_change']))
        model=self.models.get(trade_date.year)
        vector=np.array([values[c] for c in FEATURES])
        if model is None or not np.isfinite(vector).all():return None
        prediction=float(((vector-np.array(model['mean']))/np.array(model['scale']))@np.array(model['coef'])+model['intercept'])
        if prediction<self.threshold:
            self.trigger_count+=1
            return 'holding_state'
        return None
