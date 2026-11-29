"""D51 causal technical-confirmation triggers over the frozen D50 execution layer."""
from dataclasses import dataclass
import numpy as np
import pandas as pd
from core.quant.research.scaling_catalog import ScalingCatalog

POLICIES=('ma_cross','macd_cross','ma_volume','macd_volume','breakout10','breakout20','volume20','retest20')
FLAGS={'ma_cross':'ind_ma','macd_cross':'ind_macd','ma_volume':'ind_ma_volume',
    'macd_volume':'ind_macd_volume','breakout10':'ind_breakout10','breakout20':'ind_breakout20','volume20':'ind_volume20'}


def build_features(history):
    keys=['ts_code','trade_date']
    if history.duplicated(keys).any():
        raise ValueError('duplicate indicator history')
    rows=[]
    for _,g in history.sort_values(keys).groupby('ts_code',sort=False):
        c=g.continuous_close.astype(float);v=g.volume_shares.astype(float)
        ma5,ma20=c.rolling(5).mean(),c.rolling(20).mean()
        dif=c.ewm(span=12,adjust=False).mean()-c.ewm(span=26,adjust=False).mean()
        hist=dif-dif.ewm(span=9,adjust=False).mean()
        out=g[keys].copy()
        out['ind_prior10']=c.shift().rolling(10).max()
        out['ind_prior20']=c.shift().rolling(20).max()
        out['ind_prior_volume5']=v.shift().rolling(5).mean()
        out['ind_ma']=ma5.gt(ma20)&ma5.shift().le(ma20.shift())
        out['ind_macd']=hist.gt(0)&hist.shift().le(0)
        volume=v.ge(1.5*out.ind_prior_volume5)&out.ind_prior_volume5.gt(0)
        out['ind_ma_volume']=out.ind_ma&volume
        out['ind_macd_volume']=out.ind_macd&volume
        out['ind_breakout10']=c.gt(out.ind_prior10)
        out['ind_breakout20']=c.gt(out.ind_prior20)
        out['ind_volume20']=out.ind_breakout20&volume
        warm=np.arange(len(g))<119
        out.loc[warm,list(FLAGS.values())]=False
        rows.append(out)
    return pd.concat(rows,ignore_index=True)


@dataclass
class BreakoutSetup:
    ordinal: int
    level: float
    volume: float


class IndicatorAdd(ScalingCatalog):
    """One 5% confirmation add; no changes to initial buys or full exit logic."""
    def __init__(self,*args,policy,**kwargs):
        if policy not in POLICIES:
            raise ValueError('unknown indicator policy')
        super().__init__(*args,mode='half5',**kwargs)
        self.policy=policy
        self.setups={}
        self.confirmations=[]
        self.setup_events=[]

    def _action(self,state,bar,age,nav,dd):
        stage='sig_'+self.policy
        if stage in state.attempted or not 1<=age<=19:
            return None
        key=(bar.ts_code,state.entry_date)
        setup=None
        if self.policy=='retest20':
            setup=self.setups.get(key)
            if setup is not None and (int(bar.ordinal)-setup.ordinal>5 or float(bar.continuous_close)<setup.level):
                self.setup_events.append(dict(ts_code=bar.ts_code,entry_date=state.entry_date,trade_date=bar.trade_date,
                    event='invalidated',setup_ordinal=setup.ordinal,level=setup.level))
                self.setups.pop(key);setup=None
            if setup is None:
                if bool(bar.get('ind_breakout20',False)):
                    setup=BreakoutSetup(int(bar.ordinal),float(bar.ind_prior20),float(bar.volume_shares))
                    self.setups[key]=setup
                    self.setup_events.append(dict(ts_code=bar.ts_code,entry_date=state.entry_date,trade_date=bar.trade_date,
                        event='created',setup_ordinal=setup.ordinal,level=setup.level))
                return None
            adjusted_low=float(bar.low)*float(bar.continuous_close)/float(bar.close)
            trigger=(1<=int(bar.ordinal)-setup.ordinal<=5 and adjusted_low<=setup.level*1.01
                and float(bar.continuous_close)>=setup.level and float(bar.close)>=float(bar.open)
                and float(bar.volume_shares)<setup.volume and float(bar.volume_shares)<=float(bar.ind_prior_volume5))
        else:
            value=bar.get(FLAGS[self.policy],False)
            trigger=bool(value) if pd.notna(value) else False
        if not trigger:
            return None
        self.confirmations.append(dict(ts_code=bar.ts_code,entry_date=state.entry_date,trade_date=bar.trade_date,
            age=age,policy=self.policy,setup_ordinal=setup.ordinal if setup else None,
            setup_level=setup.level if setup else None,setup_volume=setup.volume if setup else None))
        return stage,'buy',.05*state.signal_nav,'notional',False
