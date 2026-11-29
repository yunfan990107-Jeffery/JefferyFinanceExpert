"""First fixed B1 event matrix; unified exits diagnose entry, not a final strategy."""
from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import replace
import json
from pathlib import Path
import time

import pandas as pd

from core.strategy_three.signals import SIGNALS
from core.strategy_two.events import StockReplay
from core.strategy_two.costs import HistoricalCostSchedule
from core.quant.engine.costs import CostModel, DEFAULTS_PATH
from core.strategy_two.inputs import ROOT, sha256_file, _write_json

OUTPUT = ROOT/'research/backtests/2026-10-25-strategy-three-b1'
PRIMARY = 'wave_confirm_h10'


def policy_specs():
    return [dict(id=f'{signal}_h{horizon}',entry_field=signal,horizon=horizon,exit_mode='fixed')
            for signal in SIGNALS for horizon in (10,20)]


def metrics(events):
    closed = events.loc[events.status.eq('closed')]
    net, stress = closed.return_10, closed.return_20
    wins, losses = net[net>0], net[net<0]
    point = events.return_10.where(events.status.eq('closed'),events.mark_return_10)
    point = point.where(~events.status.eq('rejected'),0.)
    full_loss = point.where(~events.status.str.startswith('open'),-1.)
    clean = closed.loc[~(closed.ca_approx|closed.holding_anomaly|closed.unmodeled_action)]
    def mean(series):
        return float(series.mean()) if len(series.dropna()) else None
    return dict(attempts=len(events),signal_days=events.signal_date.nunique(),closed_trades=len(closed),
        win_rate=mean(net>0),mean_net_10=mean(net),mean_net_20=mean(stress),median_net_10=mean(net.quantile([.5])),
        payoff_ratio=float(-wins.mean()/losses.mean()) if len(wins) and len(losses) else None,
        profit_factor=float(-wins.sum()/losses.sum()) if len(losses) else None,
        mean_holding_days=mean(closed.holding_days),
        p01_net_10=float(net.quantile(.01)) if len(closed) else None,
        p05_net_10=float(net.quantile(.05)) if len(closed) else None,
        mean_without_top1pct=mean(net.loc[net<=net.quantile(.99)]) if len(closed) else None,
        clean_closed=len(clean),clean_mean_net_10=mean(clean.return_10),
        rejected=int(events.status.eq('rejected').sum()),unclosed=int(events.status.str.startswith('open').sum()),
        mean_attempt_mark_10=mean(point),mean_attempt_full_loss_10=mean(full_loss))


def summarize(paths, manifest, output):
    tables = [pd.read_parquet(p) for p in paths]
    events = pd.concat(tables,ignore_index=True)
    events['signal_date'] = pd.to_datetime(events.signal_date).dt.date
    cutoff = pd.Timestamp(manifest['evaluation_signal_end']).date()
    eligible = events.loc[events.signal_date<=cutoff]
    rows, annual, periods = [], [], []
    for spec in policy_specs():
        policy = spec['id']
        group = eligible.loc[eligible.policy.eq(policy)]
        row = dict(policy=policy,**metrics(group))
        yearly = []
        for year,part in group.groupby(pd.to_datetime(group.signal_date).dt.year):
            result = dict(policy=policy,year=int(year),**metrics(part))
            annual.append(result); yearly.append(result)
        row['positive_years_2021_2025'] = sum(2021<=r['year']<=2025
            and r['mean_net_10'] is not None and r['mean_net_10']>0 for r in yearly)
        gates = dict(win_rate_55=(row['win_rate'] or 0)>=.55,
            mean_net_2pct=(row['mean_net_10'] or 0)>=.02,
            profit_factor_15=(row['profit_factor'] or 0)>=1.5,
            stress_positive=(row['mean_net_20'] or 0)>0,
            support=row['closed_trades']>=500 and row['signal_days']>=100,
            four_positive_years=row['positive_years_2021_2025']>=4)
        row['screening_target_pass'] = all(gates.values())
        row['gate_checks'] = json.dumps({k:bool(v) for k,v in gates.items()},sort_keys=True)
        rows.append(row)
        for label,lo,hi in (('2016-2020',2016,2020),('2021-onward',2021,2026)):
            part = group.loc[pd.to_datetime(group.signal_date).dt.year.between(lo,hi)]
            periods.append(dict(policy=policy,period=label,**metrics(part)))
    pd.DataFrame(rows).to_csv(output/'summary.csv',index=False)
    pd.DataFrame(annual).to_csv(output/'annual.csv',index=False)
    pd.DataFrame(periods).to_csv(output/'periods.csv',index=False)


def run(bundle, output, *, allow_diagnostic=False):
    bundle, output = Path(bundle).resolve(), Path(output).resolve()
    if output.exists():
        raise FileExistsError('fresh output required')
    source = json.loads((bundle/'manifest.json').read_text(encoding='utf-8'))
    if source['status']!='complete' or (source['diagnostic_subset'] and not allow_diagnostic):
        raise ValueError('complete non-diagnostic inputs required')
    protocol = OUTPUT/'PROTOCOL.md'
    if sha256_file(protocol)!=source['protocol_sha256']:
        raise ValueError('protocol changed after input freeze')
    for name,digest in {**source['code_hashes'],**source['dependencies']['current_hashes']}.items():
        if sha256_file(ROOT/name)!=digest:
            raise ValueError('input/runtime dependency drift: '+name)
    for name,digest in source['snapshot_hashes'].items():
        if sha256_file(bundle/name)!=digest:
            raise ValueError('master/action snapshot drift')
    paths = []
    for part in source['parts']:
        path = bundle/part['path']
        if sha256_file(path)!=part['sha256']:
            raise ValueError('feature part drift')
        paths.append(path)
    code_paths = [Path(__file__), ROOT/'core/strategy_two/events.py',ROOT/'core/strategy_two/costs.py',DEFAULTS_PATH]
    code_hashes = {str(p.relative_to(ROOT)).replace('\\','/'):sha256_file(p) for p in code_paths}
    master = pd.read_parquet(bundle/'master.parquet')
    delist = {r.ts_code:None if pd.isna(r.delist_date) else pd.Timestamp(r.delist_date).date()
              for r in master.itertuples(index=False)}
    actions = pd.read_parquet(bundle/'actions.parquet')
    actions_by_code = {c:f.reset_index(drop=True) for c,f in actions.groupby('ts_code',sort=False)}
    calendar = [pd.Timestamp(d).date() for d in source['calendar']]
    policies = policy_specs()
    output.mkdir(parents=True)
    manifest = dict(status='running',policies=policies,primary=PRIMARY,
        input_directory=str(bundle),input_manifest_sha256=sha256_file(bundle/'manifest.json'),
        protocol_sha256=source['protocol_sha256'],code_hashes=code_hashes,
        diagnostic_subset=source['diagnostic_subset'],evaluation_signal_end=source['evaluation_signal_end'],
        parts=[],counts={p['id']:dict(raw_signals=0,held_skips=0,attempts=0,status={}) for p in policies},
        costs=HistoricalCostSchedule(replace(CostModel.load_defaults(),slippage_rate=.001)).to_dict(),
        stress_slippage_rate=.002,profit_factor_basis='closed event ROI, not portfolio profit factor',
        full_cost_resimulation_20bp=False,stress_same_fills=True,historical_not_out_of_sample=True,
        goal_complete=False,production_changed=False)
    _write_json(output/'manifest.json',manifest)
    started=time.monotonic()
    try:
        for number,path in enumerate(paths):
            data = pd.read_parquet(path)
            rows = []
            for code,frame in data.groupby('ts_code',sort=True):
                frame['trade_date'] = pd.to_datetime(frame.trade_date).dt.date
                replay=StockReplay(frame,calendar,actions_by_code.get(code),delist_date=delist.get(code))
                for policy in policies:
                    events,skipped = replay.signals(policy['entry_field'],horizon=policy['horizon'])
                    count=manifest['counts'][policy['id']]
                    count['raw_signals'] += len(events)+skipped
                    count['held_skips'] += skipped
                    count['attempts'] += len(events)
                    statuses=Counter(count['status'])
                    statuses.update(e['status'] for e in events)
                    count['status']=dict(statuses)
                    rows.extend(dict(policy=policy['id'],**e) for e in events)
            if rows:
                target=output/f'events-{number:04d}.parquet'
                pd.DataFrame(rows).to_parquet(target,index=False)
                manifest['parts'].append(dict(path=target.name,rows=len(rows),sha256=sha256_file(target)))
            manifest['elapsed_seconds']=round(time.monotonic()-started,3)
            _write_json(output/'manifest.json',manifest)
            print(json.dumps(dict(phase='b1_events',parts=number+1,events=sum(p['rows'] for p in manifest['parts']),
                                 seconds=manifest['elapsed_seconds'])),flush=True)
        for policy in policies:
            count=manifest['counts'][policy['id']]
            if count['raw_signals']!=source['signals'][policy['entry_field']]:
                raise ValueError('signal mass accounting mismatch')
        summarize([output/p['path'] for p in manifest['parts']],manifest,output)
        for name,digest in code_hashes.items():
            if sha256_file(ROOT/name)!=digest:
                raise ValueError('event implementation changed during run')
        manifest.update(status='complete',elapsed_seconds=round(time.monotonic()-started,3),
            summary_hashes={n:sha256_file(output/n) for n in ('summary.csv','annual.csv','periods.csv')})
        _write_json(output/'manifest.json',manifest)
        print(json.dumps(dict(status='complete',seconds=manifest['elapsed_seconds'],goal_complete=False)),flush=True)
        return manifest
    except Exception as error:
        manifest.update(status='failed',error=f'{type(error).__name__}: {error}')
        _write_json(output/'manifest.json',manifest)
        raise


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--bundle',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--allow-diagnostic',action='store_true')
    args=parser.parse_args()
    run(args.bundle,args.output,allow_diagnostic=args.allow_diagnostic)
