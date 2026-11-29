"""Bounded B1 exit hypotheses; decisions only, execution acknowledgements explicit."""
from dataclasses import dataclass

import numpy as np
import pandas as pd


POLICIES = {name: dict(horizon=horizon) for name,horizon in (
    ('fixed10',10),('fixed20',20),('fixed60',60),('signal_low60',60),('yellow60',60),('s1_60',60),
    ('risk_no_time60',60),('risk60',60),('bbi_half60',60),('flight60',60),('3221_60',60))}


@dataclass(frozen=True)
class Decision:
    reason: str
    target_remaining: float = 0.
    stage: int = 0


class ExitRule:
    def __init__(self,policy,*,signal_low,cost_cont):
        if policy not in POLICIES or cost_cont<=0:
            raise ValueError('invalid exit policy/cost')
        self.policy,self.signal_low,self.cost_cont = policy,float(signal_low),float(cost_cont)
        self.stage,self.remaining_fraction,self.bbi_below = 0,1.,0
        self.peak_gain,self.had_profit,self.above_white = -np.inf,False,False

    def on_fill(self,quantity,total_before,action,*,complete):
        if not 0<quantity<=total_before:
            raise ValueError('invalid actual sell acknowledgement')
        self.remaining_fraction *= 1.-quantity/total_before
        if complete:
            self.stage = max(self.stage,action.stage)

    def on_close(self,bar,held):
        if held>=POLICIES[self.policy]['horizon']:
            return Decision('time_limit')
        if self.policy.startswith('fixed'):
            return None
        if bar is None:
            if self.policy in ('risk60','bbi_half60','flight60','3221_60') and held>=4 and self.peak_gain<.03:
                return Decision('failed_to_escape')
            return None
        close = float(bar['continuous_close'])
        gain = close/self.cost_cont-1.
        self.peak_gain = max(self.peak_gain,gain)
        self.had_profit = self.had_profit or gain>0
        above_before = self.above_white
        self.above_white = self.above_white or close>=float(bar['white_line'])
        if self.policy=='signal_low60':
            return Decision('signal_low') if close<self.signal_low else None
        if self.policy=='yellow60':
            return Decision('yellow_break') if close<float(bar['yellow_line']) else None
        if self.policy=='s1_60':
            return Decision('s1') if bool(bar['exit_s1']) else None
        checks = (
            (bool(bar['is_st_approx']),'st_approx'),(close<self.signal_low,'signal_low'),
            (close<float(bar['yellow_line']),'yellow_break'),
            (above_before and close<float(bar['white_line']),'white_break'),
            (self.had_profit and gain<=0,'profit_back_to_cost'),(bool(bar['exit_didi']),'didi'),
            (bool(bar['exit_s1']),'s1'),
            (self.policy!='risk_no_time60' and held>=4 and self.peak_gain<.03,'failed_to_escape'))
        for trigger,reason in checks:
            if trigger:
                return Decision(reason)
        if self.policy in ('risk60','risk_no_time60'):
            return None
        if self.policy in ('bbi_half60','flight60'):
            if self.stage>=1:
                self.bbi_below = self.bbi_below+1 if close<float(bar['exit_bbi']) else 0
                return Decision('bbi_trail') if self.bbi_below>=2 else None
            if gain+1e-12>=.05 and close>float(bar['exit_bbi']):
                if self.policy=='bbi_half60' or (held>=2 and bool(bar['exit_two_bulls'])):
                    return Decision('bbi_half' if self.policy=='bbi_half60' else 'flight_half',.5,1)
        if self.policy=='3221_60':
            stage = sum(gain+1e-12>=level for level in (.20,.35,.51875))
            if stage>self.stage:
                return Decision(f'3221_stage_{stage}',(1.,.7,.5,.3)[stage],stage)
        return None


def prepare_features(frame,history):
    if frame.empty or frame.ts_code.nunique()!=1 or frame.trade_date.duplicated().any():
        raise ValueError('one stock with unique dates required')
    if not pd.DatetimeIndex(frame.trade_date).is_monotonic_increasing:
        raise ValueError('ordered stock dates required')
    if len(history) and (history.ts_code.nunique()!=1 or history.ts_code.iloc[0]!=frame.ts_code.iloc[0]
                        or pd.Timestamp(history.trade_date.iloc[-1])>=pd.Timestamp(frame.trade_date.iloc[0])):
        raise ValueError('invalid stock history')
    columns = ['ts_code','trade_date','open','close','high','pre_close','volume_shares',
               'continuous_open','continuous_close','continuous_low']
    full = pd.concat([history.reindex(columns=columns),frame[columns]],ignore_index=True)
    if full.duplicated(['ts_code','trade_date']).any() or not pd.DatetimeIndex(full.trade_date).is_monotonic_increasing:
        raise ValueError('history dates must be unique and ordered')
    close,volume = full.continuous_close.astype(float),full.volume_shares.astype(float)
    bbi = sum(close.rolling(n,min_periods=1).mean() for n in (3,6,12,24))/4
    prior5 = volume.shift(1).rolling(5).mean()
    decline = (1.-full.close/full.pre_close)*100.
    bearish = (decline+1e-9>=3.) & full.close.lt(full.open) & volume.ge(prior5*1.5-1e-9) & prior5.gt(0)
    body = (full.close/full.open-1.).abs()*100.
    doji = full.high.ge(full.high.rolling(20).max()-1e-9) & body.le(1.+1e-9) & volume.ge(prior5*1.5-1e-9) & prior5.gt(0)
    bear = full.continuous_close.lt(full.continuous_open)
    didi = bear & bear.shift(1).fillna(False) & full.continuous_close.lt(full.continuous_low.shift(1))
    bull = full.close.gt(full.open) & ((full.close/full.pre_close-1.)*100.).ge(3.-1e-9) & close.gt(bbi)
    output = frame.reset_index(drop=True).copy()
    for name,values in dict(exit_bbi=bbi,exit_didi=didi.fillna(False),exit_s1=(bearish|doji).fillna(False),
                            exit_two_bulls=(bull & bull.shift(1).fillna(False))).items():
        output[name] = values.iloc[len(history):].to_numpy()
    return output
