"""Parameterised long-only execution experiments, isolated from production."""
from __future__ import annotations
from dataclasses import replace
import math

from core.quant.contracts import OrderSide, Signal
from core.quant.engine.events import entry_order
from core.quant.research.broad_factors import BITS, TRIGGERS
from core.quant.research.strategy_one_d23 import recent_cohort_state
from core.quant.research.strategy_one_d31_rules import ConfirmAddExecutor, ResearchExitRules


def exit_catalog():
    rows=[dict(id=f'{name}_{gate}',trigger=name,profit_gate=.05 if gate=='profit' else 0.)
          for name in TRIGGERS for gate in ('any','profit')]
    rows += [dict(id=f'giveback{n}',trigger='giveback',profit_gate=.08,drawdown=n/100) for n in (5,8,12)]
    rows += [dict(id=f'invalid{n}',trigger='invalid',profit_gate=0.,age=n) for n in (5,10)]
    rows += [dict(id='trend_extend',trigger='trend_extend',profit_gate=0.),
             dict(id='exhaustion_then_trend',trigger='exhaustion_then_trend',profit_gate=0.)]
    return rows


def position_catalog():
    rows=[dict(id=f'fixed{n}',kind='fixed',initial=n/100) for n in (5,8,10)]
    rows += [dict(id=f'atr_risk{n}',kind='atr_risk',risk=n/10000,initial=.1) for n in (20,40,60)]
    rows += [dict(id=f'vol_target{n}',kind='vol_target',target=n/1000,initial=.1) for n in (10,15,20)]
    for name,weights in [('equal',(.033,.033,.034)),('front',(.05,.03,.02)),('back',(.02,.03,.05))]:
        for step in (.5,1.):
            rows.append(dict(id=f'pyramid_{name}_{step}',kind='pyramid',initial=weights[0],weights=weights,step=step))
    for trigger in ('ma_cross','macd_cross','volume_breakout','pullback'):
        rows.append(dict(id=f'confirm_{trigger}',kind='confirm',initial=.04,weights=(.04,.06),trigger=trigger))
    rows.append(dict(id='scheduled',kind='scheduled',initial=.04,weights=(.04,.03,.03)))
    return rows


def initial_weight(config,bar):
    weight=config['initial']
    if config['kind']=='atr_risk':
        risk=float(bar.get('f_atr_pct',float('nan')))
        # The experiment retains a 7% close stop: a 2ATR sizing denominator
        # smaller than 7% would misleadingly exceed its nominal risk budget.
        weight=min(.1,config['risk']/max(.07,2*risk)) if math.isfinite(risk) and risk>0 else .025
    elif config['kind']=='vol_target':
        vol=float(bar.get('f_volatility20',float('nan')))
        weight=.1*config['target']/vol if math.isfinite(vol) and vol>0 else .025
    return min(.1,max(0.,weight))


class BroadExitRules:
    def __init__(self,states,config): self.states,self.config=states,config

    def should_exit(self,ts_code,trade_date,position,bar):
        state=self.states[ts_code]
        ResearchExitRules.observe(state,position,bar)
        cost=position.average_cost; close=float(bar['close']); adj=float(bar['continuous_close'])
        if cost>0 and close<=cost*.93: return 'stop_loss'
        if bool(bar.get('is_st_approx',False)): return 'st_approx'
        age=int(bar['ordinal'])-state.first_ordinal+1
        if age>=60: return 'safety60'
        config=self.config; trigger=config['trigger']
        bits=int(bar.get('exit_bits',0))
        def active(name): return bool(bar.get('x_'+name,False)) or bool(bits&BITS[name])
        if trigger=='invalid':
            if age>=config['age'] and close<cost*1.03: return 'broad_invalid'
        elif trigger=='giveback':
            if state.trail_active and adj<=state.peak*(1-config['drawdown']): return 'broad_giveback'
        elif trigger=='trend_extend':
            if age>=20 and (active('ma20') or active('macd_cross_down')): return 'broad_trend_extend'
        elif trigger=='exhaustion_then_trend':
            if close>cost*1.05 and (active('upper_shadow') or active('macd_div')): state.exhausted=True
            if getattr(state,'exhausted',False) and active('ma10'): return 'broad_exhaustion_confirmed'
        elif (config['profit_gate']<=0 or close>=cost*(1+config['profit_gate'])) and active(trigger):
            return 'broad_'+trigger
        return None


class BroadPositionExecutor(ConfirmAddExecutor):
    """Size before broker, add only after a real preceding fill, never reset age.

    Each add request expires after one attempt; failure stops that episode's
    sequence. Existing D23 risk controls can veto adds. No leverage or averaging
    down. Scheduled entries deliberately omit profit confirmation as a control.
    """
    def __init__(self,executor,*,states,raw,strong_dates,config,lot_size=100):
        super().__init__(executor,states=states,raw=raw,strong_dates=strong_dates,
                         variant='none',split=False,lot_size=lot_size)
        self.config=config

    def __call__(self,day,portfolio,market):
        orders=super().__call__(day,portfolio,market)
        prices=market.close_prices(day,'close'); equity=portfolio.equity(prices)
        sized=[]; cash=portfolio.cash
        for order in orders:
            if order.side==OrderSide.BUY and order.reason=='entry':
                bar=market.bar(day,order.ts_code)
                # Preserve the baseline's initial-order policy. The broker, not
                # a new close-price cash gate, decides next-open affordability.
                value=equity*initial_weight(self.config,bar)
                qty=int(value/float(bar['close'])/self.lot_size)*self.lot_size
                if qty<=0: continue
                order=replace(order,quantity=qty); cash-=qty*float(bar['close'])*1.002
            sized.append(order)
        if self.config['kind'] in {'fixed','atr_risk','vol_target'}: return sized
        cohort=recent_cohort_state(portfolio,market,day,self.recent_dates)
        blocked=(day in self.strong_dates or (cohort.valued_count>=3 and cohort.aggregate_return is not None and cohort.aggregate_return<0))
        pending=set(self.raw._pending_exit_shares)|{o.ts_code for o in sized if o.side==OrderSide.SELL}
        for code,state in self.states.items():
            pos=portfolio.positions.get(code); bar=market.bar(day,code)
            if state.first_ordinal is None or pos is None or bar is None: continue
            if not hasattr(state,'filled_stage'):
                state.filled_stage=0; state.last_fill_day=pos.last_buy_date
                state.anchor=float(bar['open'])*float(bar['continuous_close'])/float(bar['close'])
                state.frozen_atr=float(bar['f_atr_pct'])*float(bar['continuous_close'])
                state.request_day=None; state.add_failed=False
            if state.request_day is not None and day>state.request_day:
                if pos.last_buy_date>state.last_fill_day:
                    state.filled_stage+=1; state.last_fill_day=pos.last_buy_date
                    state.anchor=float(bar['open'])*float(bar['continuous_close'])/float(bar['close'])
                else: state.add_failed=True
                state.request_day=None
            if blocked or code in pending or state.add_failed: continue
            weights=self.config['weights']; next_stage=state.filled_stage+1
            if next_stage>=len(weights) or not bool(bar.get('is_entry_eligible',False)): continue
            age=int(bar['ordinal'])-state.first_ordinal+1
            if not 2<=age<=15: continue
            adj=float(bar['continuous_close']); close=float(bar['close']); kind=self.config['kind']
            if kind!='scheduled' and close<=pos.average_cost: continue
            if kind=='pyramid': triggered=adj>=state.anchor+self.config['step']*state.frozen_atr
            elif kind=='scheduled': triggered=age>=next_stage*5
            else:
                name=self.config['trigger']
                triggered=(float(bar['low'])*adj/close<=float(bar['ma5']) and adj>float(bar['ma5']) and close>float(bar['open'])) if name=='pullback' else bool(bar.get(name,False))
            if not triggered: continue
            value=min(equity*weights[next_stage],equity*.1-pos.total_shares*close,max(cash,0)/1.002)
            qty=int(max(value,0)/close/self.lot_size)*self.lot_size
            if qty<=0: continue
            sized.append(entry_order(Signal(code,day,OrderSide.BUY,0.,'add_'+self.config['id']),day,qty,price_field='open'))
            state.request_day=day; cash-=qty*close*1.002
            self.audit['add_orders']+=1
        return sized
