"""Connect actual sequential episodes to their initiating close-time signals.

No database access, approximate fill simulation or model fitting lives here.
Unfilled, held and unfinished candidates never become artificial loss labels.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from core.quant.research.broad_audit import original_order_id


def attach_executable_labels(panel, trades, orders, fills):
    keys=['ts_code','trade_date']
    if panel.duplicated(keys).any():
        raise ValueError('duplicate candidate keys')
    renamed={name:'proxy_'+name for name in ('label','label_date','entered') if name in panel}
    result=panel.rename(columns=renamed).copy()
    result['trade_date']=pd.to_datetime(result.trade_date)
    buy_orders=orders.loc[orders.side.eq('buy')].copy()
    buy_orders['signal_date']=pd.to_datetime(buy_orders.signal_date)
    if buy_orders.order_id.duplicated().any() or buy_orders.duplicated(['ts_code','signal_date']).any():
        raise ValueError('duplicate initiating orders')
    buy_fills=fills.loc[fills.side.eq('buy')].copy()
    buy_fills['order_id']=buy_fills.order_id.map(original_order_id)
    buy_fills['trade_date']=pd.to_datetime(buy_fills.trade_date)
    origins=buy_orders.set_index('order_id').to_dict('index')
    entries={}
    for oid,group in buy_fills.groupby('order_id'):
        if oid not in origins or not group.ts_code.eq(origins[oid]['ts_code']).all():
            raise ValueError('fill origin mismatch')
        entry=group.trade_date.min()
        if entry<=origins[oid]['signal_date']:
            raise ValueError('entry is not after signal')
        entries[oid]=entry
    complete={}
    for row in trades.to_dict('records'):
        oid=row['entry_order_id']
        if oid in complete or oid not in entries:
            raise ValueError('closed episode origin missing or duplicate')
        origin=origins[oid]
        signal,entry,exit_day=(pd.Timestamp(row[k]) for k in ('signal_date','entry_date','exit_date'))
        if origin['ts_code']!=row['ts_code'] or signal!=origin['signal_date'] or entry!=entries[oid]:
            raise ValueError('trade origin mismatch')
        if signal>=entry or exit_day<entry or not np.isfinite(row['return_pct']):
            raise ValueError('invalid realized episode dates or return')
        complete[oid]=dict(label_net_return=float(row['return_pct'])/100,
            label_date=exit_day,entry_date=entry,exit_date=exit_day)
    intervals={}
    for oid,entry in entries.items():
        code=origins[oid]['ts_code']
        intervals.setdefault(code,[]).append((entry,complete.get(oid,{}).get('exit_date'),oid))
    for code,periods in intervals.items():
        periods.sort(key=lambda row:row[0])
        for previous,current in zip(periods,periods[1:]):
            if previous[1] is None or current[0]<=previous[1]:
                raise ValueError(f'overlapping episodes: {code}')
    by_signal={(row['ts_code'],row['signal_date']):oid for oid,row in origins.items()}
    candidate_keys=set(map(tuple,result[keys].to_numpy()))
    if not set(by_signal).issubset(candidate_keys):
        raise ValueError('order signal missing from candidate universe')
    labels=[]
    for code,day in result[keys].itertuples(index=False,name=None):
        oid=by_signal.get((code,day))
        label=dict(episode_id=None,label_status='no_order',label_net_return=np.nan,
                   label_date=pd.NaT,entry_date=pd.NaT,exit_date=pd.NaT)
        if oid is not None:
            label['episode_id']=oid
            if oid in complete:
                label.update(complete[oid],label_status='closed')
            elif oid in entries:
                label.update(entry_date=entries[oid],label_status='open')
            else:
                label['label_status']='unfilled'
        elif any(start<=day and (end is None or day<end) for start,end,_ in intervals.get(code,[])):
            label['label_status']='blocked_by_position'
        labels.append(label)
    labeled=pd.DataFrame(labels,index=result.index)
    result=pd.concat([result,labeled],axis=1)
    result['label_win']=result.label_net_return.gt(0).astype(float).where(result.label_status.eq('closed'))
    return result


def executable_train(frame,cutoff):
    """Purge complete episodes, not a fixed number of arbitrary calendar days."""
    cutoff=pd.Timestamp(cutoff)
    return frame.loc[frame.label_status.eq('closed') & frame.label_net_return.notna()
                     & pd.to_datetime(frame.trade_date).lt(cutoff)
                     & pd.to_datetime(frame.label_date).lt(cutoff)].copy()
