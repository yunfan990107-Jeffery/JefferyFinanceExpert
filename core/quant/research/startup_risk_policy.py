"""D44 research-only partial-risk policy, cancellable trims and cost guards."""
import hashlib
import numpy as np
import pandas as pd
from core.quant.contracts import OrderRequest,OrderSide
from core.quant.engine.backtest import BacktestEngine
from core.quant.research.startup_attribution import JOINT
from core.quant.research.conditional_continuation import predict_pair


def choose_states(rows,mode,day,threshold):
    risky=[r for r in rows if r['risk_prediction']>threshold]
    if mode=='risk25':return sorted(risky,key=lambda r:(r['ts_code'],str(r['entry_date'])))
    if mode!='placebo25':return []
    def key(row):
        payload=f"7|{day}|{row['age']}|{row['ts_code']}|{row['entry_date']}"
        return hashlib.sha256(payload.encode()).hexdigest(),row['ts_code'],str(row['entry_date'])
    return sorted(rows,key=key)[:len(risky)]


class RiskPolicyEngine(BacktestEngine):
    """Keep pending-share cost basis; cancel only overlay-owned sell orders."""
    def __init__(self,*args,cancelled,**kwargs):
        super().__init__(*args,**kwargs)
        self.cancelled=cancelled
        self.cost_repairs=[]
        self.cancelled_orders=[]

    def _process_orders(self,orders,day,portfolio,result):
        remaining=[]
        for order in orders:
            if any(order.order_id==key or order.order_id.startswith(key+':r') for key in self.cancelled):
                self.cancelled_orders.append(dict(order_id=order.order_id,trade_date=day))
                continue
            position=portfolio.positions.get(order.ts_code)
            average=position.average_cost if position and order.side==OrderSide.SELL and position.pending_shares>0 else None
            before=len(result.fills)
            remaining.extend(super()._process_orders([order],day,portfolio,result))
            if average is not None and len(result.fills)>before:
                expected=average*position.total_shares
                if abs(position.cost_amount-expected)>1e-8:
                    self.cost_repairs.append(dict(ts_code=order.ts_code,trade_date=day,order_id=order.order_id,
                        pending_shares=position.pending_shares,old_cost=position.cost_amount,new_cost=expected))
                    position.cost_amount=expected
        return remaining


class StartupRiskPolicy:
    def __init__(self,provider,bars,models,mode,lot_size=100):
        if mode not in ['baseline','risk25','placebo25']:raise ValueError('unknown startup policy')
        self.provider,self.models,self.mode,self.lot_size=provider,models,mode,lot_size
        self.dates={c:np.array(g.sort_values('trade_date').trade_date,dtype='datetime64[D]')
                    for c,g in bars[['ts_code','trade_date']].groupby('ts_code')}
        self.entry_indices={}
        self.handled=set();self.full_exit=set();self.trim_ids={};self.cancelled=set()
        self.samples=[];self.requests=[];self.exposures=[];self.last_prices={}

    def __call__(self,day,portfolio,market):
        orders=self.provider(day,portfolio,market)
        self.last_prices.update(market.close_prices(day,'close'))
        equity=portfolio.equity(self.last_prices)
        self.exposures.append(dict(trade_date=day,equity=equity,market_value=portfolio.market_value(self.last_prices),
            exposure=portfolio.market_value(self.last_prices)/equity if equity>0 else 0.))
        for order in orders:
            if order.side==OrderSide.SELL:
                p=portfolio.positions.get(order.ts_code)
                key=(order.ts_code,p.last_buy_date) if p else None
                self.full_exit.add(key)
                if key in self.trim_ids:self.cancelled.add(self.trim_ids[key])
        if self.mode=='baseline' or day.year<2021 or day.year not in self.models:return orders
        fit=self.models[day.year];eligible={3:[],5:[]}
        for code,p in portfolio.positions.items():
            key=(code,p.last_buy_date)
            if p.shares<=0 or p.locked_shares>0 or key in self.full_exit:continue
            bar=market.bar(day,code)
            if bar is None:continue
            dates=self.dates[code]
            if key not in self.entry_indices:
                at=int(np.searchsorted(dates,np.datetime64(p.last_buy_date,'D')))
                if at>=len(dates) or dates[at]!=np.datetime64(p.last_buy_date,'D'):raise ValueError('actual entry bar missing')
                self.entry_indices[key]=at
            age=int(np.searchsorted(dates,np.datetime64(day,'D')))-self.entry_indices[key]+1
            if age not in eligible:continue
            v=dict(age=age,market_breadth60=float(bar['market_breadth60']),market_change5=float(bar['market_change5']),
                stop_distance=float(bar.close)/(p.average_cost*.93)-1,volatility=-float(bar['low_volatility']))
            x=np.array([[v[c] for c in JOINT]])
            prob=float(predict_pair(fit['model'],x)[1][0]) if np.isfinite(x).all() else np.nan
            row=dict(ts_code=code,entry_date=p.last_buy_date,trade_date=day,risk_prediction=prob,
                threshold=fit['threshold'],average_cost=p.average_cost,raw_close=float(bar.close),
                shares=p.shares,total_shares=p.total_shares,pending_shares=p.pending_shares,
                already_handled=key in self.handled,**v)
            self.samples.append(row)
            if key not in self.handled and np.isfinite(prob):eligible[age].append(row)
        for age,rows in eligible.items():
            for row in choose_states(rows,self.mode,day,fit['threshold']):
                key=(row['ts_code'],row['entry_date']);self.handled.add(key)
                quantity=int(row['shares']*.25)//self.lot_size*self.lot_size
                request=dict(**row,quantity=quantity,status='requested' if quantity>0 else 'below_lot')
                self.requests.append(request)
                if quantity<=0:continue
                order_id=f"startup:{row['ts_code']}:{row['entry_date']}:{day}"
                self.trim_ids[key]=order_id
                orders.append(OrderRequest(order_id,row['ts_code'],OrderSide.SELL,day,day,quantity,
                    persistent=True,reason='startup_'+self.mode))
        return orders
