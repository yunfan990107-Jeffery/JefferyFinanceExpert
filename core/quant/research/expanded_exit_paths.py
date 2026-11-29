"""Compact, execution-equivalent fixed-entry paths and fail-closed chunks.

Frozen D40 code remains unchanged. We reuse its provider and the production
engine; only flat, fully settled future calendar tails are removed.
"""
from pathlib import Path
import json
import math
import pandas as pd
from core.quant.contracts import OrderSide
from core.quant.engine.backtest import BacktestEngine
from core.quant.engine.corporate_actions import CorporateActionBook
from core.quant.research.executable_exit_paths import FixedEntryPath
from core.quant.research.matrix import closed_episode_rows
from core.quant.research.strategy_one_unlimited import _sha256

PATHS=[(3,False),(5,False),(10,False),(20,False),(20,True),(40,True)]
SCENARIOS=[f"{'risk7' if risk else 'pure'}_h{h}" for h,risk in PATHS]


def _label(entry,provider,engine,result,horizon,risk,calendar_end):
    buys=[f for f in result.fills if f.side==OrderSide.BUY]
    if len(buys)!=1 or buys[0].trade_date!=entry.entry_date or buys[0].quantity!=entry.quantity:
        raise ValueError('original buy not reproduced: '+entry.episode_id)
    closed=closed_episode_rows(result.fills,result.corporate_actions)
    position=result.final_portfolio.positions[entry.ts_code]
    owed=[day for a in engine.corporate_actions._actions
          if provider.record_holdings.get(a.record_date,0)>0 for day in [a.ex_date,a.pay_date,a.list_date]]
    pending=bool(owed and max(owed)>calendar_end)
    complete=bool(closed and position.total_shares==0 and not pending and result.final_portfolio.cash_receivable==0)
    label=dict(episode_id=entry.episode_id,ts_code=entry.ts_code,signal_date=entry.signal_date.isoformat(),
        entry_date=entry.entry_date.isoformat(),scenario=f"{'risk7' if risk else 'pure'}_h{horizon}",
        horizon=horizon,risk_stop=risk,status='complete' if complete else 'censored',
        censor_reason=None if complete else ('unsettled_action' if pending else 'unclosed_position'),
        exit_date=None,maturity_date=None,net_pnl=math.nan,return_pct=math.nan,
        economic_net_pnl=math.nan,economic_return_pct=math.nan,quantity_bought=entry.quantity,
        quantity_sold=sum(f.quantity for f in result.fills if f.side==OrderSide.SELL),
        age_at_request=provider.requests[0]['age'] if provider.requests else None,
        exit_reason=result.fills[-1].reason if len(result.fills)>1 else None,
        open_shares=position.total_shares,cash_receivable=result.final_portfolio.cash_receivable)
    if complete:
        if len(closed)!=1:raise ValueError('multiple fixed-entry closed episodes')
        cash=sum((1 if f.side==OrderSide.SELL else -1)*f.price*f.quantity-f.commission-f.stamp_duty-f.transfer_fee
                 for f in result.fills)+sum(a.cash_amount for a in result.corporate_actions)
        final=max(f.trade_date for f in result.fills if f.side==OrderSide.SELL)
        label.update(exit_date=closed[0]['exit_date'],maturity_date=max([final,*owed]).isoformat(),
            net_pnl=closed[0]['net_pnl'],return_pct=closed[0]['return_pct'],
            economic_net_pnl=round(cash,2),economic_return_pct=cash/(buys[0].price*entry.quantity)*100)
    result.path_requests=provider.requests
    return label


def replay_paths(entry,bars,calendar,actions,costs):
    bars=bars.loc[bars.ts_code.eq(entry.ts_code)].sort_values('trade_date')
    calendar=[d for d in calendar if d>=entry.signal_date]
    if not calendar:raise ValueError('empty path calendar')
    actions=actions.loc[actions.ts_code.eq(entry.ts_code)] if not actions.empty else actions
    engine=BacktestEngine(bars,1e9,costs,corporate_actions=CorporateActionBook(actions))
    results=[]
    for horizon,risk in PATHS:
        engine.market.dates=list(calendar)
        provider=FixedEntryPath(entry,bars,horizon,risk)
        def compact(day,portfolio,market):
            orders=provider(day,portfolio,market)
            position=portfolio.positions.get(entry.ts_code)
            if position is not None and position.total_shares==0 and portfolio.cash_receivable==0:
                owed=[d for a in engine.corporate_actions._actions
                      if provider.record_holdings.get(a.record_date,0)>0 for d in [a.ex_date,a.pay_date,a.list_date]]
                if not owed or max(owed)<=day:
                    # The running engine references this same list. No future
                    # price is read, and there is no reentry in a fixed episode.
                    del market.dates[market.dates.index(day)+1:]
            return orders
        result=engine.run(compact)
        results.append((_label(entry,provider,engine,result,horizon,risk,calendar[-1]),result))
    return results


def read_chunk(folder,identity):
    folder=Path(folder);marker=folder/'complete.json'
    if not marker.exists():return None
    meta=json.loads(marker.read_text(encoding='utf-8'))
    if meta['identity']!=identity:raise ValueError('checkpoint identity mismatch')
    frames={}
    for name,digest in meta['files'].items():
        path=folder/(name+'.parquet')
        if not path.exists() or _sha256(path)!=digest:raise ValueError('checkpoint hash mismatch: '+name)
        frames[name]=pd.read_parquet(path)
    return frames


def write_chunk(folder,identity,frames):
    folder=Path(folder);folder.mkdir(parents=True,exist_ok=True)
    if (folder/'complete.json').exists():
        read_chunk(folder,identity)
        raise ValueError('refusing to overwrite completed checkpoint')
    hashes={}
    for name,frame in frames.items():
        path=folder/(name+'.parquet');frame.to_parquet(path,index=False)
        hashes[name]=_sha256(path)
    (folder/'complete.json').write_text(json.dumps(dict(identity=identity,files=hashes),indent=2),encoding='utf-8')
