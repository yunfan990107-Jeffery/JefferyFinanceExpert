"""D42 expanded frozen event paths, resumable without repeated LLM work."""
from pathlib import Path
from datetime import date
from dataclasses import asdict
import argparse
import hashlib
import json
import time
import numpy as np
import pandas as pd
from core.quant.contracts import OrderSide
from core.quant.data.repository import QuantRepository
from core.quant.research import strategy_one_d33_rank as r
from core.quant.research.strategy_one_d33 import OUTPUT as SOURCE
from core.quant.research.strategy_one_d40 import settlement_bound,expected_fill_price
from core.quant.research.executable_exit_paths import EntryEpisode
from core.quant.research.expanded_exit_paths import replay_paths,read_chunk,write_chunk,SCENARIOS

OUTPUT=Path('research/backtests/2026-10-15-d42-expanded-exits')
CHUNK_SIZE=256


def preflight_ids(entries,originals,action_map):
    chosen={entries[i].episode_id for i in np.linspace(0,len(entries)-1,32,dtype=int)}
    chosen.update(originals.nlargest(5,'return_pct').index)
    chosen.update(originals.nsmallest(5,'return_pct').index)
    seasonal=[e.episode_id for e in entries if e.ts_code in action_map and e.entry_date.month in [5,6,7]]
    if seasonal:
        chosen.update(seasonal[i] for i in np.linspace(0,len(seasonal)-1,min(10,len(seasonal)),dtype=int))
    chosen.add(entries[-1].episode_id)
    return sorted(chosen)


def load_source():
    manifest=json.loads((SOURCE/'manifest.json').read_text(encoding='utf-8'))
    for name,digest in manifest['output_hashes'].items():
        if r._sha256(SOURCE/name)!=digest:raise ValueError('D33 source drift: '+name)
    fills=pd.read_csv(SOURCE/'fills.csv')
    buys=fills.loc[fills.side.eq('buy')].copy()
    orders=pd.read_csv(SOURCE/'orders.csv').set_index('order_id')
    originals=pd.read_csv(SOURCE/'trades.csv').set_index('entry_order_id')
    labels=pd.read_parquet(SOURCE/'labels.parquet')
    if len(buys)!=20061 or len(originals)!=19946 or len(labels)!=53067:
        raise ValueError('frozen event census size differs')
    entries=[EntryEpisode(row.order_id,row.ts_code,date.fromisoformat(orders.loc[row.order_id,'signal_date']),
        date.fromisoformat(row.trade_date),int(row.quantity)) for row in buys.itertuples()]
    if buys.order_id.duplicated().any():raise ValueError('multiple buys per original episode')
    audit=dict(entries=len(entries),original_closed=len(originals),source_candidate_days=len(labels),
        source_status_counts=labels.label_status.value_counts().to_dict(),
        original_closed_entry_ids=bool(set(originals.index).issubset(set(buys.order_id))))
    if not audit['original_closed_entry_ids']:raise ValueError('unlinked original episodes')
    return entries,buys.set_index('order_id'),originals,audit


def original_parity(label,original):
    if original is None:return label['status']!='complete'
    return bool(label['status']=='complete' and label['exit_date']==original.exit_date
        and all(abs(label[k]-original[k])<1e-7 for k in ['quantity_bought','quantity_sold','net_pnl','return_pct']))


def episode_frames(entry,history,calendar,actions,costs,buy,original):
    future=history.loc[history.trade_date.ge(entry.entry_date)]
    last=future.iloc[min(len(future)-1,69)].trade_date
    last=settlement_bound(actions,entry.signal_date,last,calendar[-1])
    bars=history.loc[history.trade_date.between(entry.signal_date,last)]
    days=[d for d in calendar if entry.signal_date<=d<=last]
    data={key:[] for key in ['paths','fills','orders','actions','requests']}
    audit=dict(episode_id=entry.episode_id,buy_parity=True,fees=True,next_open=True,min_cash=True,original_parity=True)
    result_paths=replay_paths(entry,bars,days,actions,costs)
    indexed=bars.set_index('trade_date')
    for label,result in result_paths:
        data['paths'].append(label)
        key=dict(episode_id=entry.episode_id,scenario=label['scenario'])
        for name,items in [('fills',result.fills),('orders',result.orders),('actions',result.corporate_actions)]:
            data[name].extend([dict(**key,**asdict(item)) for item in items])
        data['requests'].extend([dict(**key,**item) for item in result.path_requests])
        actual_buy=result.fills[0]
        audit['buy_parity'] &= all(abs(getattr(actual_buy,k)-buy[k])<1e-7
            for k in ['quantity','price','commission','stamp_duty','transfer_fee','slippage'])
        signals={o.order_id:o.signal_date for o in result.orders}
        for fill in result.fills:
            audit['next_open'] &= fill.trade_date>signals[r.original_order_id(fill.order_id)]
            raw=float(indexed.loc[fill.trade_date,'open'])
            expected=costs.costs(fill.side,fill.price,fill.quantity)
            audit['fees'] &= abs(fill.price-expected_fill_price(costs,fill.side,raw))<1e-7
            audit['fees'] &= all(abs(getattr(fill,k)-getattr(expected,k))<1e-7 for k in ['commission','stamp_duty','transfer_fee'])
        audit['min_cash'] &= result.equity_curve.cash.min()>=-1e-7
        if label['scenario']=='risk7_h20':audit['original_parity']=original_parity(label,original)
    if not all(audit[k] for k in ['buy_parity','fees','next_open','min_cash']):
        raise ValueError('entry/engine audit failed: '+entry.episode_id)
    data['episode_audit']=[audit]
    return {key:pd.DataFrame(rows) for key,rows in data.items()}


def prepare():
    entries,buys,originals,audit=load_source()
    settings=r.QuantSettings.from_env()
    # Only raw fields needed for execution, no repeated technical computation.
    from core.quant.research.matrix import ENGINE_BAR_COLUMNS
    from core.quant.research.strategy_one_d31 import FROZEN
    from core.quant.research.strategy_one_unlimited import validate_frozen_inputs
    frozen=json.loads(FROZEN.read_text(encoding='utf-8'))
    cache=validate_frozen_inputs(frozen,settings)
    start=min(e.signal_date for e in entries);end=date.fromisoformat(frozen['period']['end'])
    repo=QuantRepository(settings.db_path,read_only=True)
    try:
        bars=repo.load_standard_bars(start,end,sorted(buys.ts_code.unique()))[ENGINE_BAR_COLUMNS]
        calendar=repo.load_trade_dates(start,end)
        actions=repo.load_corporate_actions(start,end)
        version=repo.data_version()
    finally:repo.close()
    histories={code:g.sort_values('trade_date').reset_index(drop=True) for code,g in bars.groupby('ts_code')}
    action_map={code:g for code,g in actions.groupby('ts_code')} if not actions.empty else {}
    costs=r.CostModel.load_defaults()
    source_files=[SOURCE/n for n in ['fills.csv','orders.csv','trades.csv','labels.parquet','manifest.json']]
    source_files += [FROZEN,cache,Path('config/quant/defaults.json')]
    dependencies=[Path(__file__),Path(__file__).with_name('expanded_exit_paths.py'),Path(__file__).with_name('executable_exit_paths.py')]
    dependencies += [Path('core/quant/engine')/n for n in ['backtest.py','broker.py','costs.py','portfolio.py','corporate_actions.py','constraints.py']]
    identity=dict(database_version=version,period=frozen['period'],costs=costs.to_dict(),scenarios=SCENARIOS,
        spec_sha256=r._sha256(OUTPUT/'SPEC.md'),
        input_hashes={str(p):r._sha256(p) for p in source_files},
        code_hashes={str(p):r._sha256(p) for p in dependencies},chunk_size=CHUNK_SIZE)
    stamp=hashlib.sha256(json.dumps(identity,sort_keys=True).encode()).hexdigest()
    return entries,buys,originals,audit,histories,calendar,action_map,costs,identity,stamp


def run(preflight_only=False):
    OUTPUT.mkdir(parents=True,exist_ok=True)
    started=time.perf_counter()
    entries,buys,originals,audit,histories,calendar,action_map,costs,identity,stamp=prepare()
    by_id={e.episode_id:e for e in entries}
    def calculate(entry):
        return episode_frames(entry,histories[entry.ts_code],calendar,action_map.get(entry.ts_code,pd.DataFrame()),
            costs,buys.loc[entry.episode_id],originals.loc[entry.episode_id] if entry.episode_id in originals.index else None)
    chosen=preflight_ids(entries,originals,action_map)
    checks=[]
    for episode_id in dict.fromkeys(chosen):checks.append(calculate(by_id[episode_id])['episode_audit'].iloc[0].to_dict())
    r._write_json(OUTPUT/'preflight.json',dict(checked=len(checks),checks=checks,identity=stamp))
    if not all(item['original_parity'] for item in checks):raise ValueError('preflight original parity failure')
    print(f'[D42] preflight {len(checks)} episodes passed',flush=True)
    if preflight_only:return
    all_paths=[];all_audits=[]
    root=OUTPUT/'chunks'/stamp[:16]
    total=(len(entries)+CHUNK_SIZE-1)//CHUNK_SIZE
    for number,start in enumerate(range(0,len(entries),CHUNK_SIZE)):
        folder=root/f'{number:04d}'
        frames=read_chunk(folder,stamp)
        if frames is None:
            batches=[calculate(e) for e in entries[start:start+CHUNK_SIZE]]
            frames={name:pd.concat([batch[name] for batch in batches],ignore_index=True) for name in batches[0]}
            write_chunk(folder,stamp,frames)
        all_paths.append(frames['paths']);all_audits.append(frames['episode_audit'])
        print(f'[D42] chunk {number+1}/{total}, entries {min(start+CHUNK_SIZE,len(entries))}, {time.perf_counter()-started:.0f}s',flush=True)
        r._write_json(OUTPUT/'run_status.json',dict(status='running',identity=stamp,completed_chunks=number+1,total_chunks=total))
    paths=pd.concat(all_paths,ignore_index=True);checks=pd.concat(all_audits,ignore_index=True)
    checks.to_csv(OUTPUT/'episode_audit.csv',index=False)
    paths['source_parity']=paths.episode_id.map(checks.set_index('episode_id').original_parity)
    paths.to_parquet(OUTPUT/'paths.parquet',index=False)
    quarantine=checks.loc[~checks.original_parity]
    quarantine.to_csv(OUTPUT/'quarantine.csv',index=False)
    audit.update(paths=len(paths),quarantined_episodes=len(quarantine),censored_paths=int(paths.status.ne('complete').sum()),
        original_parity_episodes=int(checks.original_parity.sum()),identity=stamp,seconds=time.perf_counter()-started)
    r._write_json(OUTPUT/'audit.json',audit)
    r._write_json(OUTPUT/'registry.json',dict(identity=stamp,**identity))
    r._write_json(OUTPUT/'run_status.json',dict(status='paths_complete',identity=stamp,completed_chunks=total,total_chunks=total))
    print('[D42] paths complete',audit,flush=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--preflight-only',action='store_true')
    run(parser.parse_args().preflight_only)
