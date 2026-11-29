"""D50 bounded scaling experiments. Never imported by production selection."""
from collections import deque
from dataclasses import dataclass, field, replace
from datetime import date
import math
import numpy as np
import pandas as pd
from core.quant.contracts import OrderRequest, OrderSide, Signal
from core.quant.engine.events import entry_order, risk_exit_order
from core.quant.research.budgeted_add import buy_reserve, add_quantity
from core.quant.research.execution_budget import BudgetAuditEngine
from core.quant.research.strategy_one_d23 import recent_cohort_state

POLICIES = ('time_equal','time_front','time_back','atr_pyramid','r_pyramid',
    'breakout','pullback','vol_target','profit_ladder','chandelier','trend_restore','portfolio_taper')
CONTROLS = ('original10','half5','quarter25')
INITIAL = dict(original10=.10,half5=.05,quarter25=.025,time_equal=.0333,time_front=.05,
    time_back=.02,atr_pyramid=.025,r_pyramid=.05,breakout=.05,pullback=.05,
    vol_target=.025,profit_ladder=.05,chandelier=.05,trend_restore=.0333,portfolio_taper=.05)
TIMED = {'time_equal':((3,.0333),(6,.0334)), 'time_front':((3,.03),(6,.02)),
    'time_back':((3,.03),(6,.05)), 'chandelier':((3,.03),(6,.02)),
    'trend_restore':((3,.0333),(6,.0334)), 'portfolio_taper':((5,.05),)}


def enrich_quotes(bars):
    bars=bars.sort_values(['ts_code','trade_date']).copy()
    bars['prior_close10_high']=bars.groupby('ts_code',sort=False).continuous_close.transform(
        lambda x:x.shift(1).rolling(10,min_periods=10).max())
    return bars


@dataclass
class ScalingEpisode:
    signal_date: date
    signal_nav: float
    entry_date: date
    first_ordinal: int
    entry_price: float
    initial_atr: float
    cumulative_buy_cost: float = 0.
    last_fill_anchor: float = 0.
    last_add_fill: date | None = None
    peak: float = 0.
    previous_close: float = np.nan
    previous_ma5: float = np.nan
    previous_ma20: float = np.nan
    pullback_seen: bool = False
    exiting: bool = False
    trim_filled: bool = False
    trimmed_quantity: int = 0
    attempted: set = field(default_factory=set)


class ScalingEngine(BudgetAuditEngine):
    """Record actual fills after pending-share basis repair, not requested buys."""
    def __init__(self,*args,observer,**kwargs):
        super().__init__(*args,**kwargs)
        self.observer=observer

    def _process_orders(self,orders,day,portfolio,result):
        remaining=[]
        for order in orders:
            before=len(result.fills)
            remaining.extend(super()._process_orders([order],day,portfolio,result))
            for fill in result.fills[before:]:
                self.observer.on_fill(fill,portfolio,self.market)
        return remaining


class ScalingCatalog:
    def __init__(self,provider,*,raw,states,mode,strong_dates,costs):
        if mode not in INITIAL:
            raise ValueError('unknown D50 policy')
        self.provider,self.raw,self.states=provider,raw,states
        self.mode,self.strong_dates,self.costs=mode,strong_dates,costs
        self.pending_initial={}
        self.recent=deque(maxlen=10)
        self.last_prices={}
        self.samples,self.requests,self.exposures,self.initial_orders=[],[],[],[]
        self.nav_peak=0.
        self.taper_triggered=False
        self.taper_recovered=False
        self.taper_codes=set()

    def on_fill(self,fill,portfolio,market):
        code=fill.ts_code
        p=portfolio.positions[code]
        bar=market.bar(fill.trade_date,code)
        if fill.side==OrderSide.BUY:
            adjusted_fill=fill.price*float(bar.continuous_close)/float(bar.close)
            if fill.reason=='entry':
                meta=self.pending_initial[code]
                if code in self.states and p.total_shares>fill.quantity:
                    raise ValueError('initial entry while already holding')
                self.states[code]=ScalingEpisode(meta['signal_date'],meta['signal_nav'],fill.trade_date,
                    int(bar.ordinal),adjusted_fill,meta['initial_atr'],last_fill_anchor=adjusted_fill)
            state=self.states[code]
            state.cumulative_buy_cost+=fill.quantity*fill.price+fill.commission+fill.stamp_duty+fill.transfer_fee
            if fill.reason!='entry':
                state.last_add_fill=fill.trade_date
                state.last_fill_anchor=adjusted_fill
        elif code in self.states and str(fill.reason).startswith('d50_trim_'):
            self.states[code].trim_filled=True
            self.states[code].trimmed_quantity+=fill.quantity
        if p.total_shares<=0:
            self.states.pop(code,None)

    def _action(self,state,bar,age,nav,dd):
        """Return one candidate: stage, side, value, fraction-or-notional, mechanical."""
        m=self.mode; a=state.attempted
        close=float(bar.continuous_close); ma5=float(bar.ma5); ma20=float(bar.ma20)
        atr=float(bar.atr14); gain=close/state.entry_price-1
        if m=='profit_ladder':
            for stage,threshold in [('profit1',.07),('profit2',.14)]:
                if stage not in a and gain>=threshold:
                    return stage,'sell',.25,'fraction',False
        if m=='chandelier' and 'chandelier' not in a and close<=state.peak-3*atr:
            return 'chandelier','sell',.5,'fraction',False
        if m=='trend_restore':
            below=close<ma20 and state.previous_close<state.previous_ma20
            above=close>ma20 and state.previous_close>state.previous_ma20
            if 'trend_cut' not in a and below:
                return 'trend_cut','sell',.5,'fraction',False
            if state.trim_filled and 'restore' not in a and above and close>ma5:
                return 'restore','buy',.05*state.signal_nav,'notional',False
        if m=='portfolio_taper' and state.entry_date is not None:
            if self.taper_triggered and (bar.ts_code,state.entry_date) in self.taper_codes and 'taper' not in a:
                return 'taper','sell',.5,'fraction',False
            if state.trim_filled and self.taper_recovered and 'restore' not in a:
                return 'restore','buy',.05*state.signal_nav,'notional',False
        if state.trim_filled and m in ('profit_ladder','chandelier'):
            return None
        if m=='vol_target' and age in (3,6,9,12,15) and f'vol{age}' not in a:
            if not math.isfinite(atr) or atr<=0:
                return None
            target=float(np.clip(.005/(2*atr/close),.025,.10))*nav
            return f'vol{age}','target',target,'notional',False
        # After a risk-cut, only the single explicit restoration may add.
        if state.trim_filled and m in ('trend_restore','portfolio_taper'):
            return None
        for at,weight in TIMED.get(m,()):
            stage=f'time{at}'
            if age==at and stage not in a:
                return stage,'buy',weight*state.signal_nav,'notional',True
        if not 3<=age<=19:
            return None
        if m=='atr_pyramid' and np.isfinite(state.initial_atr) and state.initial_atr>0:
            stage=next((f'atr{i}' for i in (1,2,3) if f'atr{i}' not in a),None)
            if stage and close>=state.last_fill_anchor+.5*state.initial_atr:
                return stage,'buy',.025*state.signal_nav,'notional',False
        if m=='r_pyramid':
            for stage,threshold,weight in [('r1',.035,.03),('r2',.07,.02)]:
                if stage not in a and gain>=threshold:
                    return stage,'buy',weight*state.signal_nav,'notional',False
        if m=='profit_ladder' and 'profit_add' not in a and gain>=.035:
            return 'profit_add','buy',.05*state.signal_nav,'notional',False
        if age>10:
            return None
        if m=='breakout' and 'breakout' not in a and close>float(bar.prior_close10_high):
            return 'breakout','buy',.05*state.signal_nav,'notional',False
        reclaim=close>ma5 and state.previous_close<=state.previous_ma5
        if m=='pullback' and 'pullback' not in a and state.pullback_seen and reclaim:
            return 'pullback','buy',.05*state.signal_nav,'notional',False
        return None

    def __call__(self,day,portfolio,market):
        self.recent.append(day)
        self.last_prices.update({k:v for k,v in market.close_prices(day,'close').items()
            if np.isfinite(v) and v>0})
        nav=portfolio.equity(self.last_prices)
        self.nav_peak=max(self.nav_peak,nav)
        dd=1-nav/self.nav_peak if self.nav_peak else 0.
        if self.mode=='portfolio_taper':
            if not self.taper_triggered and dd>=.05:
                self.taper_triggered=True
                self.taper_codes={(code,state.entry_date) for code,state in self.states.items()}
            if self.taper_triggered and dd<=.025:
                self.taper_recovered=True
        orders=[]
        for order in self.provider(day,portfolio,market):
            if order.side==OrderSide.BUY:
                original_quantity=order.quantity
                q=int(order.quantity*INITIAL[self.mode]/.10//self.costs.lot_size)*self.costs.lot_size
                if q<=0:
                    continue
                order=replace(order,quantity=q)
                bar=market.bar(day,order.ts_code)
                meta=dict(signal_date=day,signal_nav=nav,initial_atr=float(bar.atr14))
                self.pending_initial[order.ts_code]=meta
                self.initial_orders.append(dict(order_id=order.order_id,ts_code=order.ts_code,
                    quantity=q,original_quantity=original_quantity,**meta))
            elif order.ts_code in self.states:
                self.states[order.ts_code].exiting=True
            orders.append(order)
        pending=set(self.raw._pending_exit_shares) | {x.ts_code for x in orders if x.side==OrderSide.SELL}
        # Raw executor intentionally skips locked shares. Close risk after an add
        # must still queue an exit for tomorrow, when T+1 unlocks those shares.
        for code,state in self.states.items():
            p=portfolio.positions[code]
            if state.last_add_fill!=day or code in pending or p.shares<=0:
                continue
            bar=market.bar(day,code)
            reason=self.raw._exit_rules.should_exit(code,day,p,bar) if bar is not None else None
            if reason is not None:
                orders.append(risk_exit_order(Signal(code,day,OrderSide.SELL,0.,reason),day,p.shares,price_field='open'))
                self.raw._pending_exit_shares[code]=p.shares
                state.exiting=True
                pending.add(code)
        prepaid=sum(buy_reserve(x.quantity,self.last_prices[x.ts_code],self.costs)
            for x in orders if x.side==OrderSide.BUY)
        available=portfolio.cash-prepaid
        cohort=recent_cohort_state(portfolio,market,day,self.recent)
        risk=cohort.valued_count>=3 and cohort.aggregate_return is not None and cohort.aggregate_return<0
        trims=[]
        for code,state in sorted(self.states.items()):
            bar=market.bar(day,code)
            if bar is None:
                continue
            p=portfolio.positions[code]
            age=int(bar.ordinal)-state.first_ordinal+1
            adjusted=float(bar.continuous_close); close=float(bar.close)
            state.peak=max(state.peak,adjusted)
            state.pullback_seen |= np.isfinite(state.initial_atr) and adjusted<=state.peak-state.initial_atr
            action=self._action(state,bar,age,nav,dd)
            status='no_trigger'; quantity=0; reserve=0.; side=''; stage=''; value=0.; mechanical=False
            max_notional=0.
            if state.exiting or code in pending:
                status='original_exit'; action=None
            if action:
                stage,side,value,kind,mechanical=action
                fixed=stage.startswith(('time','vol'))
                if fixed:
                    state.attempted.add(stage)
                if side=='target':
                    value-=p.total_shares*close
                    side='buy' if value>0 else 'sell'
                    value=abs(value)
                if side=='sell':
                    q=int(p.shares*value) if kind=='fraction' else int(value/close)
                    quantity=min(p.shares,q//self.costs.lot_size*self.costs.lot_size)
                    status='requested' if quantity else 'below_lot'
                elif age>=20:
                    status='clock_expired'
                elif day in self.strong_dates or risk:
                    status='market_or_cohort_risk'
                elif not bool(bar.get('is_entry_eligible',False)) or bool(bar.get('is_st_approx',False)) or not bool(bar.get('is_tradable',True)):
                    status='not_eligible'
                elif not mechanical and not (close>p.average_cost and adjusted>float(bar.ma5)):
                    status='cost_or_ma5_gate'
                else:
                    remaining=min(.10*state.signal_nav-p.cost_amount,.15*state.signal_nav-state.cumulative_buy_cost)
                    max_notional=min(value,remaining,.10*nav-p.total_shares*close)
                    quantity=add_quantity(max_notional,min(max(available,0.),remaining),close,self.costs)
                    reserve=buy_reserve(quantity,close,self.costs)
                    status='requested' if quantity else 'budget_below_lot'
            row=dict(ts_code=code,trade_date=day,entry_date=state.entry_date,signal_date=state.signal_date,
                age=age,first_ordinal=state.first_ordinal,signal_nav=state.signal_nav,equity=nav,cash=portfolio.cash,
                total_shares=p.total_shares,cost_amount=p.cost_amount,cumulative_buy_cost=state.cumulative_buy_cost,
                entry_price=state.entry_price,initial_atr=state.initial_atr,last_fill_anchor=state.last_fill_anchor,
                raw_close=close,adjusted_close=adjusted,peak=state.peak,pullback_seen=state.pullback_seen,
                trim_filled=state.trim_filled,exiting=state.exiting,portfolio_drawdown=dd,average_cost=p.average_cost,
                initial_reserve=prepaid,cash_available=max(available,0.),max_notional=max_notional,
                stage=stage,side=side,status=status,quantity=quantity,reserve=reserve,mechanical=mechanical,
                strong_only=day in self.strong_dates,cohort_risk=risk,value=value,
                episode_pnl=(p.total_shares*close-p.cost_amount)/state.signal_nav)
            self.samples.append(row)
            if quantity:
                state.attempted.add(stage)
                reason=f'd50_{"add" if side=="buy" else "trim"}_{self.mode}_{stage}'
                if side=='buy':
                    order=entry_order(Signal(code,day,OrderSide.BUY,0.,reason),day,quantity,price_field='open')
                    orders.append(order)
                    available-=reserve
                else:
                    order=OrderRequest(f'd50:{code}:{state.entry_date}:{day}:{stage}',code,OrderSide.SELL,
                        day,day,quantity,persistent=False,reason=reason,price_field='open')
                    trims.append(order)
                self.requests.append(dict(**row,order_id=order.order_id,persistent=False))
            state.previous_close,state.previous_ma5,state.previous_ma20=adjusted,float(bar.ma5),float(bar.ma20)
        # Pending ordinary list is processed in this order; trim proceeds are NOT
        # included in sizing despite being available after an actual execution.
        value=portfolio.market_value(self.last_prices)
        self.exposures.append(dict(trade_date=day,equity=nav,cash=portfolio.cash,market_value=value,
            exposure=value/nav if nav else 0.,cost_value=sum(p.cost_amount for p in portfolio.positions.values()),
            portfolio_drawdown=dd,initial_reserve=prepaid))
        return trims+orders
