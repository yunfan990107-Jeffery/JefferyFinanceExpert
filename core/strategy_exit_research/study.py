"""Run bounded exit experiments on actual frozen D23 fills, not a new account."""
from dataclasses import asdict, replace
from datetime import date
from pathlib import Path
import time

import numpy as np
import pandas as pd

from core.quant.engine.costs import CostModel, DEFAULTS_PATH
from core.quant.research.executable_exit_paths import EntryEpisode
from core.quant.research.matrix import closed_episode_rows
from core.strategy_exit_research.policy import CORE, State, decide
from core.strategy_exit_research.replay import replay
from core.strategy_resonance.inputs import ROOT, SOURCE, SNAPSHOT, read_json, verify_ids
from core.strategy_two.inputs import _write_json, sha256_file

OUT = ROOT/'research/backtests/2026-11-07-d57-state-exits'


def lock_inputs():
    ids = {}
    for name, h in read_json(SNAPSHOT/'manifest.json')['hashes'].items():
        ids[str(SNAPSHOT/name)] = h
    for bp in (10, 20):
        old = SOURCE/f'round2-label-free/D23_slip{bp}'
        for name, h in read_json(old/'complete.json')['hashes'].items():
            ids[str(old/name)] = h
        ids[str(old/'complete.json')] = sha256_file(old/'complete.json')
    for path in (OUT/'PLAN.md', DEFAULTS_PATH, *Path(__file__).parent.glob('*.py'),
                 ROOT/'core/quant/research/expanded_exit_paths.py', ROOT/'core/quant/research/executable_exit_paths.py',
                 ROOT/'core/quant/research/startup_risk_policy.py'):
        ids[str(path)] = sha256_file(path)
    verify_ids(ids)
    return ids


def verify_buy(result, buy):
    actual = result.fills[0]
    assert actual.trade_date.isoformat()==buy.trade_date
    for field in ('quantity', 'price', 'commission', 'stamp_duty', 'transfer_fee', 'slippage'):
        if abs(getattr(actual, field)-getattr(buy, field))>1e-7:
            raise ValueError('frozen buy mismatch '+buy.order_id+': '+field)


def verify_original(result, original):
    closed = closed_episode_rows(result.fills, result.corporate_actions)
    if original is None:
        assert not closed, 'open original unexpectedly closed'
        return
    if len(closed)!=1:
        raise ValueError('frozen exit not reproduced '+original.entry_order_id)
    trade = closed[0]
    for field in ('exit_date', 'quantity_bought', 'quantity_sold', 'exit_reason'):
        if trade[field]!=getattr(original, field):
            raise ValueError(f'baseline mismatch {original.entry_order_id} {field}: {trade[field]} vs {getattr(original, field)}')
    for field in ('net_pnl','return_pct'):
        if abs(trade[field]-getattr(original, field))>1e-7:
            raise ValueError('baseline cash mismatch '+original.entry_order_id+' '+field)


def volume_state(stock, entry_index):
    past, current = stock.iloc[max(0,entry_index-20):entry_index], stock.iloc[entry_index:entry_index+5]
    if (len(past)!=20 or len(current)!=5 or past.volume_shares.mean()<=0
            or current.volume_shares.sum()<=0 or pd.concat([past.adj_factor,current.adj_factor]).nunique()!=1):
        return 'unknown'
    ratio = current.volume_shares.mean()/past.volume_shares.mean()
    movements = np.diff(np.r_[current.open.iloc[0]*current.adj_factor.iloc[0],current.continuous_close])
    share = current.volume_shares.to_numpy()[movements<0].sum()/current.volume_shares.sum()
    return 'pressure' if ratio>=1 and share>=.6 else 'quiet' if ratio<=.8 else 'mixed'


def run(output=OUT/'core-v1'):
    output = Path(output)
    if output.exists():
        raise FileExistsError('fresh D57 run required')
    ids = lock_inputs()
    output.mkdir()
    started = time.monotonic()
    manifest = dict(status='running', phase='baseline_and_core', production_changed=False,
                    source_hashes=ids, completed=[], modes=['baseline', *CORE])
    _write_json(output/'manifest.json', manifest)
    calendar = [date.fromisoformat(d) for d in read_json(SNAPSHOT/'context.json')['calendar']]
    actions = pd.read_parquet(SNAPSHOT/'actions.parquet')
    action_groups = dict(tuple(actions.groupby('ts_code', sort=False)))
    positions = []
    for bp in (10,20):
        old = SOURCE/f'round2-label-free/D23_slip{bp}'
        fills = pd.read_csv(old/'fills.csv', float_precision='round_trip')
        buys = fills.loc[fills.side.eq('buy')]
        orders = pd.read_csv(old/'orders.csv').set_index('order_id')
        originals = {r.entry_order_id:r for r in pd.read_csv(old/'trades.csv').itertuples()}
        positions.append((bp, buys, orders, originals))
    codes = sorted({c for _,b,_,_ in positions for c in b.ts_code})
    bars = pd.read_parquet(SNAPSHOT/'bars.parquet', filters=[('ts_code','in',codes)])
    bars.trade_date = pd.to_datetime(bars.trade_date).dt.date
    by_code = {c:f.sort_values('trade_date').reset_index(drop=True) for c,f in bars.groupby('ts_code',sort=False)}
    try:
        for bp, buys, orders, originals in positions:
            costs = replace(CostModel.load_defaults(), slippage_rate=bp/10000)
            labels, all_fills, all_orders, all_actions, observations = [], [], [], [], []
            for i, buy in enumerate(buys.itertuples(),1):
                base_id = buy.order_id.split(':r')[0]
                signal = date.fromisoformat(orders.loc[base_id,'signal_date'])
                entry = EntryEpisode(base_id,buy.ts_code,signal,date.fromisoformat(buy.trade_date),int(buy.quantity))
                stock = by_code[buy.ts_code]
                window = stock.loc[stock.trade_date.ge(signal)]
                corporate = action_groups.get(buy.ts_code,pd.DataFrame())
                label, states, result = replay(entry,window,calendar,corporate,costs,'baseline')
                verify_buy(result,buy)
                verify_original(result,originals.get(base_id))
                volume = volume_state(stock,int(stock.trade_date.searchsorted(entry.entry_date)))
                for state in states:
                    observations.append(dict(episode_id=base_id,ts_code=buy.ts_code,signal_date=signal,
                        entry_date=entry.entry_date,volume_state=volume if state['age']==5 else None, **state))
                for mode in ('baseline',*CORE):
                    state_list = [State(**{k:s[k] for k in State.__dataclass_fields__})
                                  for s in states if not s['hard_exit']]
                    applied = mode!='baseline' and any(decide(mode,s) for s in state_list)
                    if applied:
                        evaluated, _, run_result = replay(entry,window,calendar,corporate,costs,mode)
                        verify_buy(run_result,buy)
                    else:
                        evaluated,run_result = dict(label,scenario=mode), result
                    reused = mode!='baseline' and not applied
                    labels.append(dict(slippage_bp=bp,reused_baseline=reused,**evaluated))
                    if not reused:
                        key = dict(episode_id=base_id,scenario=mode,slippage_bp=bp)
                        all_fills.extend(dict(**key, **asdict(f)) for f in run_result.fills)
                        all_orders.extend(dict(**key, **asdict(o)) for o in run_result.orders)
                        all_actions.extend(dict(**key, **asdict(a)) for a in run_result.corporate_actions)
                if i%50==0:
                    print(f'D57 {bp}bp {i}/{len(buys)} replayed',flush=True)
            folder = output/f'slip{bp}'; folder.mkdir()
            for name, rows in [('paths',labels),('fills',all_fills),('orders',all_orders),
                               ('actions',all_actions),('states',observations)]:
                pd.DataFrame(rows).to_parquet(folder/(name+'.parquet'),index=False)
            manifest['completed'].append(dict(bp=bp,entries=len(buys),baseline_closed=len(originals),paths=len(labels)))
            _write_json(output/'manifest.json', manifest)
        verify_ids(ids)
        manifest.update(status='complete',elapsed_seconds=time.monotonic()-started,
            artifacts={str(p.relative_to(output)):sha256_file(p) for p in output.rglob('*.parquet')})
        _write_json(output/'manifest.json', manifest)
        print(manifest['completed'],flush=True)
    except Exception as exc:
        manifest.update(status='failed',error=f'{type(exc).__name__}: {exc}')
        _write_json(output/'manifest.json', manifest)
        raise


if __name__ == '__main__':
    run()
