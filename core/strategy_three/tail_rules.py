"""Three bounded loss protections on top of frozen pure-flight mechanics."""
from dataclasses import replace
import numpy as np
import pandas as pd

from core.strategy_three.exit_rules import Decision
from core.strategy_three.profit_rules import ProfitRule
from core.strategy_three.replay_kernel_v2 import ReplayKernel

POLICIES={p:dict(horizon=60) for p in ('pure_flight60','cost7_flight60','atr3_flight60','staged_flight60')}


def with_atr(frame,history):
    pieces=[]
    for table in (history,frame):
        part=table.copy()
        if 'continuous_high' not in part:
            part['continuous_high']=part.high*part.continuous_close/part.close
        pieces.append(part[['ts_code','trade_date','continuous_high','continuous_low','continuous_close']])
    full=pd.concat(pieces,ignore_index=True)
    if full.ts_code.nunique()!=1 or full.trade_date.duplicated().any() or not pd.DatetimeIndex(full.trade_date).is_monotonic_increasing:
        raise ValueError('ordered unique stock ATR history required')
    previous=full.continuous_close.shift(1)
    tr=pd.concat([full.continuous_high-full.continuous_low,
                  (full.continuous_high-previous).abs(),(full.continuous_low-previous).abs()],axis=1).max(axis=1)
    atr=tr.rolling(20,min_periods=20).mean().shift(1)
    result=frame.reset_index(drop=True).copy()
    result['prior_atr20']=atr.iloc[len(history):].to_numpy()
    return result


class TailRule(ProfitRule):
    def __init__(self,policy,*,signal_low,cost_cont):
        if policy not in POLICIES: raise ValueError('unregistered tail policy')
        super().__init__('pure_flight60',signal_low=signal_low,cost_cont=cost_cont)
        self.exit_name,self.signal_atr=policy,None

    def on_close(self,bar,held):
        if held>=60: return Decision('time_limit')
        if bar is None: return None
        close=float(bar['continuous_close'])
        if self.exit_name=='atr3_flight60':
            if self.signal_atr is None:
                self.signal_atr=float(bar['prior_atr20'])
                if not np.isfinite(self.signal_atr) or self.signal_atr<=0:
                    raise ValueError('invalid signal ATR')
            if close<=self.cost_cont-3*self.signal_atr+1e-12: return Decision('atr3')
        if self.exit_name=='cost7_flight60' and close<=self.cost_cont*.93+1e-12:
            return Decision('cost7')
        if self.exit_name=='staged_flight60':
            if close<=self.cost_cont*.90+1e-12: return Decision('cost10')
            if close<=self.cost_cont*.93+1e-12 and self.remaining_fraction>.5+1e-12:
                return Decision('risk_half7',.5,0)
        action=super().on_close(bar,held)
        if self.exit_name=='staged_flight60' and action is not None and action.reason=='flight_half':
            action=replace(action,target_remaining=self.remaining_fraction*.5)
        return action


class TailReplay(ReplayKernel):
    policies=POLICIES
    rule_factory=TailRule
