"""Arithmetic audit from fills/earned rights, independent of exit decisions."""
from dataclasses import replace
from datetime import timedelta

import numpy as np
import pandas as pd

from core.quant.contracts import OrderSide
from core.quant.engine.costs import CostModel
from core.strategy_two.costs import HistoricalCostSchedule

SCHEDULES={s:HistoricalCostSchedule(replace(CostModel.load_defaults(),slippage_rate=s/10000.)) for s in (10,20)}


def day(value):
    return pd.Timestamp(value).date()


def audit_event(event,quotes=None):
    ledger=list(event.get('ledger',[]));rights=list(event.get('rights',[]))
    if event['status']=='rejected':
        assert not ledger and event['entry_quantity']==0
        return
    assert ledger and ledger[0]['side']=='buy' and event['status']!='pending_entry'
    assert sum(f['side']=='buy' for f in ledger)==1
    assert len(ledger)==event['n_fills']
    entry=day(ledger[0]['trade_date']);initial=int(ledger[0]['quantity'])
    assert initial==event['entry_quantity'] and entry==day(event['entry_date'])
    def listed(r,t):
        effective=max(day(r['ex_date']),day(r['list_date']),day(r['record_date'])+timedelta(days=1))
        return effective<=t
    for r in rights:
        record=day(r['record_date'])
        expected=initial+sum(int(p['stock']) for p in rights if day(p['record_date'])<record and listed(p,record))
        expected-=sum(int(f['quantity']) for f in ledger if f['side']=='sell' and day(f['trade_date'])<=record)
        assert expected==r['base_shares']>0
    debit={10:0.,20:0.};proceeds={10:0.,20:0.};sold=0
    previous=entry
    for fill in ledger:
        trade,decision=day(fill['trade_date']),day(fill['signal_date'])
        assert decision<trade and trade>=previous and int(fill['quantity'])>0
        previous=trade
        side=OrderSide(fill['side']);qty=int(fill['quantity'])
        if side==OrderSide.SELL:
            available=initial+sum(int(r['stock']) for r in rights if listed(r,trade))-sold
            assert trade>entry and 0<qty<=available
            sold+=qty
        if quotes is not None:
            bar=quotes[trade]
            assert np.isclose(float(bar['open']),fill['raw_price'],rtol=0,atol=1e-9)
            assert bar['is_tradable'] and not bar['is_suspended']
            capacity=int(float(bar['volume_shares'])*SCHEDULES[10].base.max_volume_participation//100)*100
            assert qty<=capacity
            if side==OrderSide.BUY:
                assert float(bar['open'])<float(bar['up_limit'])*(1.-1e-9)
            else:
                assert float(bar['open'])>float(bar['down_limit'])*(1.+1e-9)
        for slip in (10,20):
            model=SCHEDULES[slip].at(trade)
            price=model.fill_price(side,float(fill['raw_price']))
            fees=model.costs(side,price,qty).total
            if slip==10:
                assert np.isclose(price,fill['price'],rtol=0,atol=1e-10)
                assert np.isclose(fees,fill['commission']+fill['stamp_duty']+fill['transfer_fee'],rtol=0,atol=1e-8)
            if side==OrderSide.BUY:
                debit[slip]+=qty*price+fees
            else:
                proceeds[slip]+=qty*price-fees
    remaining=initial+sum(int(r['stock']) for r in rights)-sold
    cash=sum(float(r['cash']) for r in rights)
    assert remaining==event['remaining_shares']>=0
    assert np.isclose(cash,event['cash_dividends'],rtol=0,atol=1e-8)
    assert np.isclose(debit[10],event['buy_debit_10'],rtol=0,atol=1e-8)
    if event['status']=='closed':
        assert remaining==0 and day(event['exit_date'])==day(ledger[-1]['trade_date'])
        for slip in (10,20):
            actual=(proceeds[slip]+cash-debit[slip])/debit[slip]
            assert np.isclose(actual,event[f'return_{slip}'],rtol=0,atol=1e-10)
    else:
        assert event['status'].startswith('open') and pd.isna(event['return_10'])
        if quotes:
            last=quotes[max(quotes)]['close']
            for slip in (10,20):
                actual=(proceeds[slip]+cash-debit[slip]+remaining*last)/debit[slip]
                assert np.isclose(actual,event[f'mark_return_{slip}'],rtol=0,atol=1e-10)
