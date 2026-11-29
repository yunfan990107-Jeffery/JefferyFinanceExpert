"""Resume audited entry inputs/targets after request-column failure, no rerun."""
from pathlib import Path
from shutil import copy2
import argparse
import json
import time

import duckdb
import pandas as pd

from core.strategy_three.entry_study import KEYS, analyze
from core.strategy_three.exit_audit import audit_event
from core.strategy_three.profit_rules import ProfitReplay
from core.strategy_three.replay_kernel_v2 import ReplayKernel
from core.strategy_three.study import OUTPUT
from core.strategy_two.inputs import ROOT,sha256_file,_write_json


def control_requests(targets,links):
    actual=targets[KEYS].merge(links.rename(columns={'trade_date':'signal_date'}),
        on=['cohort','group','ts_code','signal_date'],how='left',validate='many_to_one')
    if not actual.matched.notna().all():
        raise ValueError('every target needs a frozen peer record')
    # Drop the target's code before assigning the peer code to the same name.
    selected=actual.loc[actual.matched,['signal_date','policy','control_0','control_1','control_2']]
    requests=selected.melt(id_vars=['signal_date','policy'],value_vars=['control_0','control_1','control_2'],
                           value_name='ts_code')[['ts_code','signal_date','policy']].dropna().drop_duplicates()
    return requests.sort_values(['ts_code','signal_date','policy']).reset_index(drop=True)


def run(previous,output):
    previous,output=Path(previous).resolve(),Path(output).resolve()
    if output.exists(): raise FileExistsError('fresh output required')
    old=json.loads((previous/'manifest.json').read_text(encoding='utf-8'))
    assert old['status']=='failed' and old['error'].startswith('ValueError: value_name (ts_code)')
    assert len(old['event_parts'])==55 and not old['control_parts']
    for name,digest in old['source_identities'].items(): assert sha256_file(Path(name))==digest,name
    assert sha256_file(previous/'input-freeze.json')==old['input_freeze_sha256']
    for kind in ('context_parts','match_parts','event_parts'):
        for p in old[kind]: assert sha256_file(previous/p['path'])==p['sha256'],p['path']
    frozen=json.loads((previous/'input-freeze.json').read_text(encoding='utf-8'))
    for name,key in [('market.parquet','market_sha256'),('coverage.csv','coverage_sha256')]:
        assert sha256_file(previous/name)==frozen[key]
    database=Path(old['source_database']);wal=Path(str(database)+'.wal')
    assert sha256_file(database)==old['source_sha256'] and not (wal.exists() and wal.stat().st_size)
    output.mkdir(parents=True);start=time.monotonic()
    m=dict(old);counts=m.pop('counts');m.pop('error');m.update(status='running',phase='controls')
    identities=dict(old['source_identities'])
    identities.update({str(p):sha256_file(p) for p in (Path(__file__),previous/'manifest.json')})
    m.update(source_identities=identities,reused_from=str(previous),target_recomputed=False,
             target_events=sum(p['rows'] for p in old['event_parts']))
    for p in [p for kind in ('context_parts','match_parts','event_parts') for p in old[kind]]:
        copy2(previous/p['path'],output/p['path'])
    for name in ('market.parquet','coverage.csv'): copy2(previous/name,output/name)
    pd.DataFrame(counts).to_csv(output/'counts.csv',index=False)
    freeze=dict(frozen,source_identities=identities,reused_target_parts=m['event_parts'],
                reused_target_manifest_sha256=sha256_file(previous/'manifest.json'))
    _write_json(output/'input-freeze.json',freeze)
    m['input_freeze_sha256']=sha256_file(output/'input-freeze.json')
    _write_json(output/'manifest.json',m)
    con=duckdb.connect()
    try:
        events=pd.concat([pd.read_parquet(output/p['path']) for p in m['event_parts']],ignore_index=True)
        events['signal_date']=pd.to_datetime(events.signal_date).dt.date
        links=pd.concat([pd.read_parquet(output/p['path']) for p in m['match_parts']],ignore_index=True)
        links['trade_date']=pd.to_datetime(links.trade_date).dt.date
        requests=control_requests(events,links)
        requests.to_parquet(output/'control-requests.parquet',index=False)
        m['control_requests_sha256']=sha256_file(output/'control-requests.parquet')
        _write_json(output/'manifest.json',m)
        tasks=dict(tuple(requests.groupby('ts_code',sort=False)))
        bundle=Path(m['source_bundle']);source=json.loads((bundle/'manifest.json').read_text(encoding='utf-8'))
        em=json.loads((OUTPUT/'exit-v1/manifest.json').read_text(encoding='utf-8'))
        for name,digest in source['snapshot_hashes'].items(): assert sha256_file(bundle/name)==digest,name
        actions=pd.read_parquet(bundle/'actions.parquet');action_map=dict(tuple(actions.groupby('ts_code',sort=False)))
        master=pd.read_parquet(bundle/'master.parquet')
        delist={r.ts_code:None if pd.isna(r.delist_date) else pd.Timestamp(r.delist_date).date() for r in master.itertuples(index=False)}
        calendar=[pd.Timestamp(d).date() for d in m['calendar']]
        for index,part in enumerate(source['parts']):
            assert sha256_file(bundle/part['path'])==part['sha256']
            f=em['feature_parts'][index];assert sha256_file(OUTPUT/'exit-v1'/f['path'])==f['sha256']
            frame=pd.read_parquet(bundle/part['path'])
            features=pd.read_parquet(OUTPUT/'exit-v1'/f['path'])
            for table in (frame,features): table['trade_date']=pd.to_datetime(table.trade_date).dt.date
            frame=frame.merge(features,on=['ts_code','trade_date'],validate='one_to_one');rows=[]
            for code,stock in frame.groupby('ts_code',sort=True):
                if code not in tasks: continue
                engines={'fixed20':ReplayKernel(stock,calendar,action_map.get(code),delist_date=delist.get(code)),
                         'pure_flight60':ProfitReplay(stock,calendar,action_map.get(code),delist_date=delist.get(code))}
                quotes={calendar[i]:bar for i,bar in engines['fixed20'].bars.items()}
                for task in tasks[code].itertuples(index=False):
                    event=engines[task.policy].event_policy(task.signal_date,task.policy)
                    audit_event(event,quotes);rows.append(event)
            if rows:
                target=output/f'controls-{index:04d}.parquet';pd.DataFrame(rows).to_parquet(target,index=False)
                m['control_parts'].append(dict(path=target.name,rows=len(rows),sha256=sha256_file(target)))
            _write_json(output/'manifest.json',m)
            print(json.dumps(dict(phase='entry_controls',parts=index+1,events=sum(p['rows'] for p in m['control_parts']))),flush=True)
        controls=pd.concat([pd.read_parquet(output/p['path']) for p in m['control_parts']],ignore_index=True)
        controls['signal_date']=pd.to_datetime(controls.signal_date).dt.date
        assert len(controls)==len(requests)
        cutoff=pd.Timestamp(m['evaluation_signal_end']).date()
        summary,annual,paired,family=analyze(events,links,controls,[d for d in calendar if d<=cutoff],
            pd.read_csv(OUTPUT/'profit-isolation-v2/global-testing-family.csv'))
        summary.to_csv(output/'summary.csv',index=False);annual.to_csv(output/'annual.csv',index=False)
        paired.to_parquet(output/'paired-events.parquet',index=False);family.to_csv(output/'global-testing-family.csv',index=False)
        for name,digest in identities.items(): assert sha256_file(Path(name))==digest,name
        assert sha256_file(database)==m['source_sha256'] and not (wal.exists() and wal.stat().st_size)
        names=('market.parquet','coverage.csv','control-requests.parquet','counts.csv','summary.csv','annual.csv',
               'global-testing-family.csv','paired-events.parquet')
        m.update(status='complete',phase='complete',control_events=len(controls),candidate_passes=int(summary.candidate_pass.sum()),
            recovery_elapsed_seconds=round(time.monotonic()-start,3),output_hashes={n:sha256_file(output/n) for n in names})
        _write_json(output/'manifest.json',m);return m
    except Exception as error:
        m.update(status='failed',error=f'{type(error).__name__}: {error}');_write_json(output/'manifest.json',m);raise
    finally: con.close()


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--previous',type=Path,default=OUTPUT/'entry-quality-v1')
    parser.add_argument('--output',type=Path,default=OUTPUT/'entry-quality-v2')
    args=parser.parse_args();result=run(args.previous,args.output)
    print(json.dumps({k:result[k] for k in ('status','target_events','control_events','candidate_passes','recovery_elapsed_seconds')}),flush=True)
