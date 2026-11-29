"""Industry-based early/late exits and same-frequency observable controls."""
from bisect import bisect_right
from dataclasses import asdict, replace
from datetime import date
from pathlib import Path

import pandas as pd

from core.quant.engine.costs import CostModel
from core.quant.research.executable_exit_paths import EntryEpisode
from core.strategy_resonance.inputs import SOURCE, SNAPSHOT, read_json, verify_ids
from core.strategy_exit_research.study import OUT, verify_buy
from core.strategy_exit_research.replay import replay
from core.strategy_exit_research.context import relative_return
from core.strategy_exit_research.policy import State, decide
from core.strategy_two.inputs import _write_json, sha256_file

MODES = ('industry5','extend25','industry_depth5','break_depth5','extend_pnl25')


def frequency_control(frame, *, ascending):
    result = set()
    for _, group in frame.groupby('trade_date',sort=True):
        n = int(group.target.sum())
        result.update(group.sort_values(['gain','episode_id'],ascending=[ascending,True]).head(n).episode_id)
    return result


def run():
    output = OUT/'sector-v1'
    if output.exists():
        raise FileExistsError('fresh sector output required')
    core, context = OUT/'core-v1', OUT/'context-v1'
    ids = {}
    for folder in (core,context):
        m = read_json(folder/'manifest.json')
        assert m['status']=='complete'
        verify_ids(m['source_hashes'])
        ids.update(m['source_hashes'])
        for name,h in m['artifacts'].items():
            ids[str(folder/name)] = h
        ids[str(folder/'manifest.json')] = sha256_file(folder/'manifest.json')
    for p in (Path(__file__),Path(__file__).with_name('context.py')):
        ids[str(p)] = sha256_file(p)
    verify_ids(ids)
    output.mkdir()
    manifest = dict(status='running',source_hashes=ids,completed=[],production_changed=False,
        synthetic_control_relative='extend_pnl25 uses constant +1 only as an activation switch, not a measured peer return')
    _write_json(output/'manifest.json',manifest)
    industry,own,market = [pd.read_parquet(context/(n+'.parquet')) for n in ('industry','own','market')]
    for f in (industry,own,market):
        f.trade_date=pd.to_datetime(f.trade_date).dt.date
    baskets={(r.industry,r.trade_date):(r.members,r.return_sum) for r in industry.itertuples()}
    members={(r.ts_code,r.trade_date):(r.industry,r.daily_return) for r in own.loc[own.basket_member].itertuples()}
    industries={(r.ts_code,r.trade_date):r.industry for r in own.itertuples()}
    market['change5']=market.breadth60.diff(5)
    changes=dict(zip(market.trade_date,market.change5))
    calendar=[date.fromisoformat(d) for d in read_json(SNAPSHOT/'context.json')['calendar']]
    bars=pd.read_parquet(SNAPSHOT/'bars.parquet',filters=[('ts_code','in',list(own.ts_code.unique()))])
    bars.trade_date=pd.to_datetime(bars.trade_date).dt.date
    stocks={c:f.sort_values('trade_date').reset_index(drop=True) for c,f in bars.groupby('ts_code')}
    actions=pd.read_parquet(SNAPSHOT/'actions.parquet')
    books=dict(tuple(actions.groupby('ts_code',sort=False)))
    for bp in (10,20):
        states=pd.read_parquet(core/f'slip{bp}/states.parquet')
        for c in ('trade_date','signal_date','entry_date'):
            states[c]=pd.to_datetime(states[c]).dt.date
        relative={}; row_rel=[]
        for r in states.itertuples():
            rel=None
            if r.age in (5,20):
                stock=stocks[r.ts_code]; now=int(stock.trade_date.searchsorted(r.trade_date))
                start=int(stock.trade_date.searchsorted(r.entry_date)) if r.age==5 else now-4
                industry_id=industries.get((r.ts_code,r.signal_date))
                if start>=0 and industry_id and pd.notna(industry_id):
                    first=stock.trade_date.iloc[start]
                    days=calendar[bisect_right(calendar,first):bisect_right(calendar,r.trade_date)]
                    rel=relative_return(r.ts_code,industry_id,days,
                        stock.continuous_close.iloc[now]/stock.continuous_close.iloc[start]-1,baskets,members)
                if rel is not None:
                    relative.setdefault(r.episode_id,{})[r.age]=rel
            row_rel.append(rel)
        states['relative']=row_rel
        active=states.loc[~states.hard_exit].copy()
        early=active.loc[active.age.eq(5)&active.gain.le(0)].copy()
        early['target']=early.relative.notna()&early.relative.le(-.02)
        early_control=frequency_control(early.loc[early.relative.notna()],ascending=True)
        breaks=active.loc[active.age.eq(5)&active.gain.le(0)].copy()
        breaks['target']=breaks.close.lt(breaks.prior_min)
        break_control=frequency_control(breaks,ascending=True)
        late=active.loc[active.age.eq(20)&active.gain.ge(.05)&active.close.gt(active.ma5)&active.relative.notna()].copy()
        late['target']=late.relative.gt(0)
        late_control=frequency_control(late,ascending=False)
        batch=early.groupby(['signal_date','trade_date']).agg(batch_n=('episode_id','size'),
            batch_underwater=('gain',lambda x:x.le(0).mean())).reset_index()
        # Denominator includes every still-active member, not just underwater members.
        all5=active.loc[active.age.eq(5)]
        batch=all5.groupby(['signal_date','trade_date']).agg(batch_n=('episode_id','size'),
            batch_underwater=('gain',lambda x:x.le(0).mean())).reset_index()
        states=states.merge(batch,on=['signal_date','trade_date'],how='left',validate='many_to_one')
        states['market_change5']=states.trade_date.map(changes)
        states['batch_state']=states.apply(lambda r:'unknown' if pd.isna(r.batch_n) or r.batch_n<3 or pd.isna(r.market_change5)
            else 'systemic' if r.batch_underwater>=2/3 and r.market_change5<0 else 'other',axis=1)
        states.to_parquet(output/f'states-slip{bp}.parquet',index=False)
        base=pd.read_parquet(core/f'slip{bp}/paths.parquet')
        base=base.loc[base.scenario.eq('baseline')].set_index('episode_id')
        old=SOURCE/f'round2-label-free/D23_slip{bp}'
        fills=pd.read_csv(old/'fills.csv',float_precision='round_trip')
        buys=fills.loc[fills.side.eq('buy')]
        orders=pd.read_csv(old/'orders.csv').set_index('order_id')
        costs=replace(CostModel.load_defaults(),slippage_rate=bp/10000)
        labels=[]; ledgers=dict(fills=[],orders=[],actions=[])
        for buy in buys.itertuples():
            key=buy.order_id.split(':r')[0]
            entry=EntryEpisode(key,buy.ts_code,date.fromisoformat(orders.loc[key,'signal_date']),date.fromisoformat(buy.trade_date),int(buy.quantity))
            source=base.loc[key].to_dict()
            stock=stocks[buy.ts_code]; window=stock.loc[stock.trade_date.ge(entry.signal_date)]
            rstates=active.loc[active.episode_id.eq(key)]
            for mode in MODES:
                rel=relative.get(key,{})
                if mode in ('industry5','extend25'):
                    selected=any(decide(mode,State(**{f:r[f] for f in State.__dataclass_fields__})) for r in rstates.to_dict('records'))
                    replay_mode=mode
                elif mode in ('industry_depth5','break_depth5'):
                    selected=key in (early_control if mode=='industry_depth5' else break_control)
                    replay_mode='cost5'
                else:
                    selected=key in late_control
                    replay_mode='extend25';rel={20:1.0}
                if selected:
                    label,_,result=replay(entry,window,calendar,books.get(buy.ts_code,pd.DataFrame()),costs,replay_mode,rel)
                    verify_buy(result,buy)
                    k=dict(episode_id=key,scenario=mode,slippage_bp=bp)
                    for name,rows in [('fills',result.fills),('orders',result.orders),('actions',result.corporate_actions)]:
                        ledgers[name].extend(dict(**k,**asdict(r)) for r in rows)
                else:
                    label=dict(source,episode_id=key)
                labels.append(dict(label,scenario=mode,slippage_bp=bp,reused_baseline=not selected))
        for name,frame in [('paths',pd.DataFrame(labels)),*[(n,pd.DataFrame(v)) for n,v in ledgers.items()]]:
            frame.to_parquet(output/f'{name}-slip{bp}.parquet',index=False)
        manifest['completed'].append(dict(bp=bp,paths=len(labels)))
        _write_json(output/'manifest.json',manifest)
        print('D57 sector/control paths',bp,len(labels),flush=True)
    verify_ids(ids)
    manifest.update(status='complete',artifacts={p.name:sha256_file(p) for p in output.glob('*.parquet')})
    _write_json(output/'manifest.json',manifest)


if __name__ == '__main__':
    run()
