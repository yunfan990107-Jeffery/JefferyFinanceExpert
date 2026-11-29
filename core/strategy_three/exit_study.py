"""Registered, common-entry B1 exit comparison; no entry or parameter search."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import time

import duckdb
import numpy as np
import pandas as pd

from core.strategy_three.controls import _manifest_parts
from core.strategy_three.exit_rules import POLICIES,prepare_features
from core.strategy_three.exit_replay import ExitReplay
from core.strategy_three.study import OUTPUT,metrics
from core.strategy_two.analysis import block_interval,holm
from core.strategy_two.inputs import ROOT,sha256_file,_write_json

COHORTS = ('strict_plus_v2','strict_four')
FEATURES = ('exit_bbi','exit_didi','exit_s1','exit_two_bulls')


def point(frame,slip):
    value = frame[f'return_{slip}'].where(frame.status.eq('closed'),frame[f'mark_return_{slip}'])
    return value.where(~frame.status.eq('rejected'),0.)


def analyze(events,calendar):
    data=events.copy()
    keys=['cohort','ts_code','signal_date']
    if data.duplicated(keys+['policy']).any():
        raise ValueError('duplicate common-entry outcome')
    for slip in (10,20):
        data[f'point_{slip}']=point(data,slip)
    baseline=data.loc[data.policy.eq('fixed20'),keys+['point_10','point_20']].rename(columns={'point_10':'base10','point_20':'base20'})
    long=data.loc[data.policy.eq('fixed60'),keys+['point_10']].rename(columns={'point_10':'long10'})
    data=data.merge(baseline,on=keys,how='left',validate='many_to_one').merge(long,on=keys,how='left',validate='many_to_one')
    data['increment_10'],data['increment_20']=data.point_10-data.base10,data.point_20-data.base20
    rows,annual=[],[]
    for cohort in COHORTS:
        for policy in POLICIES:
            group=data.loc[data.cohort.eq(cohort)&data.policy.eq(policy)]
            row=dict(cohort=cohort,policy=policy,**metrics(group))
            interval=block_interval(group,calendar,seed=20261026)
            closed=group.loc[group.status.eq('closed')]
            clean=group.loc[~(group.ca_approx|group.holding_anomaly|group.unmodeled_action)]
            def mean(s):
                return float(s.mean()) if len(s.dropna()) else None
            row.update(paired_attempts=interval['n'],delta_vs_h20=interval['mean'],ci_low=interval['low'],ci_high=interval['high'],
                p_value=interval['p_value'],delta20_vs_h20=mean(group.increment_20),delta_vs_h60=mean(group.point_10-group.long10),
                clean_delta_vs_h20=mean(clean.increment_10),date_equal_net_10=mean(group.groupby('signal_date').point_10.mean()),
                date_equal_delta_vs_h20=mean(group.groupby('signal_date').increment_10.mean()))
            positive=0
            for year in range(2016,2027):
                part=group.loc[pd.to_datetime(group.signal_date).dt.year.eq(year)]
                item=dict(cohort=cohort,policy=policy,year=year,**metrics(part),delta_vs_h20=mean(part.increment_10))
                annual.append(item)
                positive += int(2021<=year<=2025 and (item['mean_net_10'] or 0)>0)
            row['positive_years_2021_2025']=positive
            rows.append(row)
    for cohort in COHORTS:
        family=[r for r in rows if r['cohort']==cohort and r['policy']!='fixed20']
        for row,p in zip(family,holm([r['p_value'] for r in family],family_size=10)):
            row['holm_p']=p
    for row in rows:
        row['candidate_pass']=bool((row['mean_net_10'] or 0)>=.02 and (row['win_rate'] or 0)>=.50
            and (row['profit_factor'] or 0)>=1.3 and (row['mean_net_20'] or 0)>0
            and row['closed_trades']>=500 and row['signal_days']>=100 and row['positive_years_2021_2025']>=4
            and (row['ci_low'] or 0)>0 and row.get('holm_p',1)<.05 and (row['date_equal_net_10'] or 0)>0)
        row['gap_to_d23_win']=(row['win_rate']-.5306) if row['win_rate'] is not None else None
        row['gap_to_d23_mean']=(row['mean_net_10']-.0315) if row['mean_net_10'] is not None else None
    return pd.DataFrame(rows),pd.DataFrame(annual),data


def run(bundle,strict,output):
    bundle,strict,output=(Path(p).resolve() for p in (bundle,strict,output))
    if output.exists():
        raise FileExistsError('fresh output required')
    source=json.loads((bundle/'manifest.json').read_text(encoding='utf-8'))
    prior=json.loads((strict/'manifest.json').read_text(encoding='utf-8'))
    paths=_manifest_parts(bundle,source)
    if prior['status']!='complete' or prior['source_identities'][str(bundle/'manifest.json')]!=sha256_file(bundle/'manifest.json'):
        raise ValueError('strict source identity mismatch')
    for kind in ('signal_parts','history_parts','event_parts'):
        for part in prior[kind]:
            if sha256_file(strict/part['path'])!=part['sha256']:
                raise ValueError('strict evidence part drift')
    for name,digest in prior['output_hashes'].items():
        if sha256_file(strict/name)!=digest:
            raise ValueError('strict output drift')
    identities={str(p):sha256_file(p) for p in (bundle/'manifest.json',strict/'manifest.json',OUTPUT/'EXIT-PROTOCOL.md',
        Path(__file__),Path(__file__).with_name('exit_rules.py'),Path(__file__).with_name('exit_replay.py'),
        Path(__file__).with_name('controls.py'),Path(__file__).with_name('study.py'),
        ROOT/'docs/quant/strategies/strategy-01-double5-cash-value-breadth/final-validation-2026-10-20.md')}
    for name,digest in {**source['code_hashes'],**source['dependencies']['current_hashes']}.items():
        if sha256_file(ROOT/name)!=digest:
            raise ValueError('frozen dependency drift '+name)
        identities[str(ROOT/name)]=digest
    for name,digest in source['snapshot_hashes'].items():
        if sha256_file(bundle/name)!=digest:
            raise ValueError('snapshot drift')
    database=Path(source['source']);wal=Path(str(database)+'.wal')
    if sha256_file(database)!=source['source_sha256'] or (wal.exists() and wal.stat().st_size):
        raise ValueError('source database drift or active WAL')
    calendar=[pd.Timestamp(d).date() for d in source['calendar']]
    cutoff=calendar[-62]
    output.mkdir(parents=True)
    manifest=dict(status='running',phase='features',source_bundle=str(bundle),strict_run=str(strict),source_identities=identities,
        source_sha256=source['source_sha256'],calendar=source['calendar'],evaluation_signal_end=str(cutoff),
        policies=POLICIES,cohorts=COHORTS,primary=dict(cohort='strict_plus_v2',policy='flight60'),
        feature_parts=[],history_parts=[],event_parts=[],cohort_counts={},baseline_parity=True,
        costs=prior['costs'],full_cost_resimulation_20bp=False,historical_exploratory=True,
        fixed_entry_attribution_not_portfolio=True,production_changed=False,goal_complete=False)
    _write_json(output/'manifest.json',manifest)
    started=time.monotonic();connection=duckdb.connect(str(database),read_only=True)
    try:
        for index,path in enumerate(paths):
            data=pd.read_parquet(path)
            history=connection.execute('''SELECT d.ts_code,d.trade_date,d.open,d.close,d.high,d.pre_close,d.vol*100. AS volume_shares,
                d.open*a.adj_factor AS continuous_open,d.close*a.adj_factor AS continuous_close,d.low*a.adj_factor AS continuous_low
                FROM raw_daily d JOIN raw_adj_factor a USING(ts_code,trade_date)
                WHERE d.trade_date>=? AND d.trade_date<? AND d.ts_code IN (SELECT unnest(?))
                QUALIFY row_number() OVER(PARTITION BY d.ts_code ORDER BY d.trade_date DESC)<=24
                ORDER BY d.ts_code,d.trade_date''',[source['history_start'],source['start'],list(data.ts_code.unique())]).df()
            history['trade_date']=pd.to_datetime(history.trade_date).dt.date
            by_code=dict(tuple(history.groupby('ts_code',sort=False)));pieces=[]
            for code,stock in data.groupby('ts_code',sort=True):
                f=prepare_features(stock.sort_values('trade_date').reset_index(drop=True),by_code.get(code,history.iloc[:0]))
                pieces.append(f[['ts_code','trade_date',*FEATURES]])
            for kind,table,name in (('feature_parts',pd.concat(pieces,ignore_index=True),f'exit-features-{index:04d}.parquet'),
                                    ('history_parts',history,f'history-{index:04d}.parquet')):
                target=output/name;table.to_parquet(target,index=False)
                manifest[kind].append(dict(path=name,rows=len(table),sha256=sha256_file(target)))
            print(json.dumps(dict(phase='exit_features',parts=index+1)),flush=True)
    except Exception as error:
        manifest.update(status='failed',error=f'{type(error).__name__}: {error}')
        _write_json(output/'manifest.json',manifest);raise
    finally:
        connection.close()
    try:
        if sha256_file(database)!=source['source_sha256'] or (wal.exists() and wal.stat().st_size):
            raise ValueError('database changed during exit feature build')
        connection=duckdb.connect()
        try:
            pure=connection.read_parquet([str(strict/p['path']) for p in prior['event_parts']]).filter("policy='strict_four_h20'").df()
            plus=pd.read_parquet(strict/'strict-plus-v2-events.parquet')
            plus=plus.loc[plus.policy.eq('strict_plus_v2_h20')]
            pure['cohort'],plus['cohort']='strict_four','strict_plus_v2'
            cohort=pd.concat([plus,pure],ignore_index=True)
            cohort['signal_date']=pd.to_datetime(cohort.signal_date).dt.date
            cohort=cohort.loc[cohort.signal_date<=cutoff].sort_values(['cohort','ts_code','signal_date']).reset_index(drop=True)
        finally:
            connection.close()
        if cohort.duplicated(['cohort','ts_code','signal_date']).any():
            raise ValueError('duplicate entry cohort')
        cohort.to_parquet(output/'cohort.parquet',index=False)
        manifest['cohort_counts']=cohort.groupby('cohort').size().to_dict()
        manifest['cohort_sha256']=sha256_file(output/'cohort.parquet')
        _write_json(output/'input-freeze.json',dict(features=manifest['feature_parts'],history=manifest['history_parts'],
            cohort_sha256=manifest['cohort_sha256'],cohort_counts=manifest['cohort_counts'],source_identities=identities))
        manifest['input_freeze_sha256']=sha256_file(output/'input-freeze.json')
        manifest['phase']='events';_write_json(output/'manifest.json',manifest)
        tasks=dict(tuple(cohort.groupby('ts_code',sort=False)))
        actions=pd.read_parquet(bundle/'actions.parquet');action_map=dict(tuple(actions.groupby('ts_code',sort=False)))
        master=pd.read_parquet(bundle/'master.parquet')
        delist={r.ts_code:None if pd.isna(r.delist_date) else pd.Timestamp(r.delist_date).date() for r in master.itertuples(index=False)}
        for index,path in enumerate(paths):
            data=pd.read_parquet(path).merge(pd.read_parquet(output/manifest['feature_parts'][index]['path']),
                on=['ts_code','trade_date'],how='left',validate='one_to_one')
            if data[list(FEATURES)].isna().any().any():
                raise ValueError('missing frozen exit features')
            rows=[]
            for code,stock in data.groupby('ts_code',sort=True):
                if code not in tasks:
                    continue
                replay=ExitReplay(stock,calendar,action_map.get(code),delist_date=delist.get(code))
                for task in tasks[code].itertuples(index=False):
                    for policy in POLICIES:
                        event=replay.event_policy(task.signal_date,policy)
                        entry=None if pd.isna(task.entry_date) else pd.Timestamp(task.entry_date).date()
                        if event['entry_date']!=entry or event['entry_quantity']!=task.entry_quantity:
                            raise ValueError('entry changed across exits')
                        if policy=='fixed20':
                            exit_date=None if pd.isna(task.exit_date) else pd.Timestamp(task.exit_date).date()
                            if event['status']!=task.status or event['exit_date']!=exit_date or event['n_fills']!=task.n_fills:
                                raise ValueError('fixed20 execution differs from frozen baseline')
                            for field in ('return_10','return_20','mark_return_10','remaining_shares','cash_dividends','buy_debit_10'):
                                if not np.isclose(event[field],getattr(task,field),rtol=0,atol=1e-10,equal_nan=True):
                                    raise ValueError('fixed20 economic parity failed: '+field)
                        rows.append(dict(cohort=task.cohort,**event))
            if rows:
                target=output/f'events-{index:04d}.parquet';pd.DataFrame(rows).to_parquet(target,index=False)
                manifest['event_parts'].append(dict(path=target.name,rows=len(rows),sha256=sha256_file(target)))
            _write_json(output/'manifest.json',manifest)
            print(json.dumps(dict(phase='b1_exit_events',parts=index+1,events=sum(p['rows'] for p in manifest['event_parts']),seconds=round(time.monotonic()-started,2))),flush=True)
        events=pd.concat([pd.read_parquet(output/p['path']) for p in manifest['event_parts']],ignore_index=True)
        if len(events)!=len(cohort)*len(POLICIES):
            raise ValueError('event cohort mass mismatch')
        events['signal_date']=pd.to_datetime(events.signal_date).dt.date
        summary,annual,paired=analyze(events,[d for d in calendar if d<=cutoff])
        summary.to_csv(output/'summary.csv',index=False);annual.to_csv(output/'annual.csv',index=False)
        paired.to_parquet(output/'paired-events.parquet',index=False)
        case=paired.loc[paired.cohort.eq('strict_plus_v2')&paired.policy.isin(('flight60','3221_60'))]
        case=pd.concat([case.nsmallest(6,'increment_10'),case.nlargest(6,'increment_10')]).drop_duplicates(['cohort','policy','ts_code','signal_date'])
        case.drop(columns=['ledger','rights']).to_csv(output/'cases.csv',index=False)
        for name,digest in identities.items():
            if sha256_file(Path(name))!=digest:
                raise ValueError('input/protocol/implementation changed during run')
        names=('summary.csv','annual.csv','paired-events.parquet','cases.csv','cohort.parquet')
        manifest.update(status='complete',phase='complete',elapsed_seconds=round(time.monotonic()-started,3),
            event_count=len(events),candidate_passes=int(summary.candidate_pass.sum()),
            output_hashes={n:sha256_file(output/n) for n in names})
        _write_json(output/'manifest.json',manifest)
        return manifest
    except Exception as error:
        manifest.update(status='failed',error=f'{type(error).__name__}: {error}')
        _write_json(output/'manifest.json',manifest);raise


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--bundle',type=Path,default=ROOT/'data/strategy_three/2026-10-25-b1-v1')
    parser.add_argument('--strict',type=Path,default=OUTPUT/'strict-b1-v1')
    parser.add_argument('--output',type=Path,default=OUTPUT/'exit-v1')
    args=parser.parse_args();result=run(args.bundle,args.strict,args.output)
    print(json.dumps({k:result[k] for k in ('status','event_count','candidate_passes','elapsed_seconds')}),flush=True)
