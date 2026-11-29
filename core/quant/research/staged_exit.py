"""Small weighted nonlinear models and staged exits, isolated research code."""
import numpy as np
import pandas as pd
from core.quant.research.holding_state_exit import FEATURES,episode_weights,observe,training_rows
from core.quant.research.strategy_one_optimization import _StrategyOneExitRules


def fit_tree(x,y,w,depth=3,min_rows=500,min_weight=30):
    x=np.asarray(x,float);y=np.asarray(y,float);w=np.asarray(w,float)
    if len(x)==0 or len(x)!=len(y) or len(y)!=len(w):raise ValueError('invalid training shape')
    if not np.isfinite(x).all() or not np.isfinite(y).all() or not np.isfinite(w).all() or (w<=0).any():
        raise ValueError('training must be finite with positive weights')
    edges=[np.unique(np.quantile(x[:,c],np.arange(.1,1,.1))) for c in range(x.shape[1])]
    bins=np.column_stack([np.searchsorted(e,x[:,c],side='left') for c,e in enumerate(edges)])

    def grow(ids,level):
        weights=w[ids];target=y[ids];total=weights.sum();sy=np.dot(weights,target)
        node={'value':float(sy/total),'rows':len(ids),'weight':float(total)}
        if level==0 or len(ids)<2*min_rows or total<2*min_weight:return node
        best=None;gain=1e-12
        for c,e in enumerate(edges):
            n=len(e)+1;b=bins[ids,c]
            count=np.cumsum(np.bincount(b,minlength=n))[:-1]
            wl=np.cumsum(np.bincount(b,weights=weights,minlength=n))[:-1]
            yl=np.cumsum(np.bincount(b,weights=weights*target,minlength=n))[:-1]
            valid=(count>=min_rows)&(len(ids)-count>=min_rows)&(wl>=min_weight)&(total-wl>=min_weight)
            score=np.full(len(e),-np.inf)
            score[valid]=yl[valid]**2/wl[valid]+(sy-yl[valid])**2/(total-wl[valid])-sy**2/total
            k=int(np.argmax(score))
            if score[k]>gain:gain=float(score[k]);best=(c,k,float(e[k]))
        if best is None:return node
        c,k,threshold=best;left=bins[ids,c]<=k
        node.update(feature=c,threshold=threshold,gain=gain,
                    left=grow(ids[left],level-1),right=grow(ids[~left],level-1))
        return node
    return grow(np.arange(len(x)),depth)


def predict_tree(tree,x):
    x=np.asarray(x,float)
    if x.ndim!=2 or not np.isfinite(x).all():raise ValueError('prediction must be finite matrix')
    result=np.empty(len(x))
    def visit(node,ids):
        if 'feature' not in node:result[ids]=node['value'];return
        left=x[ids,node['feature']]<=node['threshold']
        visit(node['left'],ids[left]);visit(node['right'],ids[~left])
    visit(tree,np.arange(len(x)))
    return result


def forward_train(panel,cutoff):
    end=pd.concat([pd.to_datetime(panel.label_date),pd.to_datetime(panel.original_exit)],axis=1).max(axis=1)
    final=end.groupby(panel.episode_id).transform('max')
    return panel.loc[final.lt(pd.Timestamp(cutoff))&pd.to_datetime(panel.trade_date).lt(pd.Timestamp(cutoff))&panel.target.notna()].copy()


def annual_trees(panel,forward=False):
    models={};audit=[]
    for year in range(2021,2027):
        train=(forward_train if forward else training_rows)(panel,pd.Timestamp(f'{year}-01-01')).dropna(subset=FEATURES)
        if train.episode_id.nunique()<100:raise ValueError('insufficient complete training episodes')
        tree=fit_tree(train[FEATURES].to_numpy(float),train.target.to_numpy(float),episode_weights(train).to_numpy(float))
        models[year]=tree
        audit.append(dict(year=year,rows=len(train),episodes=train.episode_id.nunique(),
            max_label_date=str(pd.to_datetime(train.label_date).max().date()),
            max_original_exit=str(pd.to_datetime(train.original_exit).max().date()) if forward else None,tree=tree))
    return models,audit


def extension_allowed(prediction,close,ma20,ma5,require_trend):
    return bool(np.isfinite(prediction) and prediction>=.005 and
                (not require_trend or (close>ma20 and ma5>ma20)))


def stage_exit_reason(age,mode,remaining_prediction,forward_prediction,close,ma20,ma5):
    minimum=5 if mode=='early5' else 8
    if mode in {'early5','early8','combined'} and minimum<=age<20 and remaining_prediction<-.01:
        return 'nonlinear_early'
    if mode in {'extend','extend_trend','combined'} and age>=20:
        if not extension_allowed(forward_prediction,close,ma20,ma5,mode!='extend'):
            return 'extension_rejected'
    return None


class StagedExitRules(_StrategyOneExitRules):
    def __init__(self,*args,models,mode,**kwargs):
        super().__init__(*args,**kwargs)
        self.models,self.mode,self.states=models,mode,{}
    def should_exit(self,code,day,position,bar):
        extended=self.mode in {'extend','extend_trend','combined'}
        self._params['max_holding_days']=40 if extended and day.year>=2021 else 20
        original=super().should_exit(code,day,position,bar)
        if original:return original
        close=float(bar['continuous_close']);anchor=float(bar['open'])*close/float(bar['close'])
        v=observe(self.states,code,position.last_buy_date,int(bar['ordinal']),close,anchor)
        v.update(distance5=close/float(bar['ma5'])-1,distance20=close/float(bar['ma20'])-1,
            volatility=-float(bar['low_volatility']),momentum=float(bar['momentum_change']))
        vector=np.array([[v[c] for c in FEATURES]])
        remaining=self.models['remaining'].get(day.year)
        future=self.models['forward'].get(day.year)
        finite=np.isfinite(vector).all()
        before=predict_tree(remaining,vector)[0] if finite and remaining else np.nan
        after=predict_tree(future,vector)[0] if finite and future else np.nan
        return stage_exit_reason(v['age'],self.mode,before,after,close,float(bar['ma20']),float(bar['ma5']))
