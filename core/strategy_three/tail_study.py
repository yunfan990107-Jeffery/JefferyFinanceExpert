"""Common-entry loss protection attribution and stronger B1 peer controls."""
from pathlib import Path
import argparse
import json
import time

import duckdb
import numpy as np
import pandas as pd

from core.strategy_three.entry_study import pair_events
from core.strategy_three.exit_audit import audit_event
from core.strategy_three.exit_study import point
from core.strategy_three.profit_study import assert_parity
from core.strategy_three.study import OUTPUT,metrics
from core.strategy_three.tail_rules import POLICIES,TailReplay
from core.strategy_three.tail_inputs import build
from core.strategy_two.analysis import block_interval,holm
from core.strategy_two.inputs import ROOT,sha256_file,_write_json

COHORTS=('strict_plus_v2','strict_four')
BASE='pure_flight60'
KEYS=['cohort','ts_code','signal_date']


def tail_measures(new,old):
    frame=pd.concat([new.rename('new'),old.rename('old')],axis=1).dropna()
    if frame.empty:return dict(es5=np.nan,es5_gain=np.nan,winner_retention=np.nan,loss10_rate=np.nan)
    k=max(1,int(np.ceil(.05*len(frame))));w=max(1,int(np.ceil(.1*len(frame))))
    base_es=float(frame.old.nsmallest(k).mean());new_es=float(frame.new.nsmallest(k).mean())
    winners=frame.old.nlargest(w).index;total=float(frame.loc[winners,'old'].sum())
    return dict(es5=new_es,es5_gain=new_es-base_es,
        winner_retention=float(frame.loc[winners,'new'].sum()/total) if total>0 else np.nan,
        loss10_rate=float(frame.new.lt(-.10).mean()))


def analyze(targets,matches,controls,calendar,previous_family):
    data=pair_events(targets,matches,controls)
    base=data.loc[data.policy.eq(BASE),KEYS+['point_10','return_10']].rename(columns={'point_10':'base_point10','return_10':'base_return10'})
    data=data.merge(base,on=KEYS,how='left',validate='many_to_one')
    data['delta_stop']=data.point_10-data.base_point10
    rows,annual,tests=[],[],[]
    for cohort in COHORTS:
        for policy in POLICIES:
            g=data.loc[data.cohort.eq(cohort)&data.policy.eq(policy)]
            closed=g.loc[g.status.eq('closed')]
            row=dict(cohort=cohort,policy=policy,**metrics(g),**tail_measures(closed.return_10,closed.base_return10),
                date_equal_net_10=g.groupby('signal_date').point_10.mean().mean(),
                matching_coverage=g.increment_10.notna().mean(),positive_years_2021_2025=0)
            style=block_interval(g,calendar,seed=20261027)
            row.update(style_increment=style['mean'],style_ci_low=style['low'],style_ci_high=style['high'],
                style_p=style['p_value'],style_pairs=style['n'],
                date_equal_style_increment=g.groupby('signal_date').increment_10.mean().mean(),
                clean_style_increment=g.loc[g.clean_pair,'increment_10'].mean(),
                style_increment20=g.increment_20.mean())
            tests.append(dict(cohort=cohort,policy=policy,test='style',p_value=style['p_value']))
            for year in range(2016,2027):
                ys=g.loc[pd.to_datetime(g.signal_date).dt.year.eq(year)]
                item=dict(cohort=cohort,policy=policy,year=year,**metrics(ys));annual.append(item)
                row['positive_years_2021_2025']+=int(2021<=year<=2025 and (item['mean_net_10'] or 0)>0)
            if policy!=BASE:
                delta=g[['signal_date','delta_stop']].rename(columns={'delta_stop':'increment_10'})
                s=block_interval(delta,calendar,seed=20261027)
                row.update(stop_delta=s['mean'],stop_ci_low=s['low'],stop_ci_high=s['high'],stop_p=s['p_value'])
                tests.append(dict(cohort=cohort,policy=policy,test='stop',p_value=s['p_value']))
                row['risk_tradeoff_point']=bool(row['closed_trades']>=300 and row['signal_days']>=100
                    and row['es5_gain']>=.03 and row['stop_delta']>=-.0025 and (row['mean_net_20'] or 0)>0
                    and row['date_equal_net_10']>0 and row['winner_retention']>=.8 and row['unclosed']==0)
            else:row['risk_tradeoff_point']=False
            rows.append(row)
    assert len(tests)==14 and len(previous_family)==50
    family=previous_family[['cohort','policy','p_value']].copy();family['test']='previous'
    family=pd.concat([family,pd.DataFrame(tests)],ignore_index=True)
    family['global_holm64']=holm(family.p_value.tolist(),family_size=64)
    lookup={(r.cohort,r.policy,r.test):r.global_holm64 for r in family.iloc[-14:].itertuples(index=False)}
    for row in rows:
        row['style_holm64']=lookup[row['cohort'],row['policy'],'style']
        row['stop_holm64']=lookup.get((row['cohort'],row['policy'],'stop'),np.nan)
        row['risk_improvement_evidence']=bool(row['risk_tradeoff_point'] and row.get('stop_ci_low',0)>0 and row['stop_holm64']<.05)
        row['candidate_pass']=bool((row['win_rate'] or 0)>=.55 and (row['mean_net_10'] or 0)>=.02
            and (row['profit_factor'] or 0)>=1.5 and (row['mean_net_20'] or 0)>0 and row['closed_trades']>=500
            and row['signal_days']>=100 and row['positive_years_2021_2025']>=4 and row['date_equal_net_10']>0
            and row['matching_coverage']>=.8 and (row['style_ci_low'] or 0)>0 and row['style_holm64']<.05)
    return pd.DataFrame(rows),pd.DataFrame(annual),data,family


def run(output):
    output=Path(output).resolve()
    if output.exists():raise FileExistsError('fresh output required')
    output.mkdir(parents=True);started=time.monotonic()
    inputs=output/'inputs';im=build(inputs)
    parent=Path(im['parent_run']);pm=json.loads((parent/'manifest.json').read_text(encoding='utf-8'))
    bundle=Path(im['source_bundle']);source=json.loads((bundle/'manifest.json').read_text(encoding='utf-8'))
    exits=OUTPUT/'exit-v1';em=json.loads((exits/'manifest.json').read_text(encoding='utf-8'))
    identities=dict(im['source_identities']);identities[str(Path(__file__))]=sha256_file(Path(__file__))
    identities[str(inputs/'manifest.json')]=sha256_file(inputs/'manifest.json')
    m=dict(status='running',phase='events',input_directory=str(inputs),source_identities=identities,
        source_bundle=str(bundle),parent_run=str(parent),calendar=source['calendar'],evaluation_signal_end=im['evaluation_signal_end'],
        target_parts=[],control_parts=[],policies=POLICIES,goal_complete=False,production_changed=False,
        historical_exploratory=True,full_cost_resimulation_20bp=False,fixed_entry_attribution_not_portfolio=True)
    _write_json(output/'manifest.json',m)
    con=duckdb.connect()
    try:
        cohort=pd.read_parquet(inputs/'cohort.parquet');cohort['signal_date']=pd.to_datetime(cohort.signal_date).dt.date
        tasks=dict(tuple(cohort.groupby('ts_code',sort=False)))
        matches=pd.read_parquet(inputs/'matches.parquet');matches['trade_date']=pd.to_datetime(matches.trade_date).dt.date
        selected=matches.loc[matches.matched,['trade_date','control_0','control_1','control_2']]
        requests=selected.melt(id_vars='trade_date',value_vars=['control_0','control_1','control_2'],value_name='ts_code')
        requests=requests[['ts_code','trade_date']].rename(columns={'trade_date':'signal_date'}).dropna().drop_duplicates()
        requests=requests.sort_values(['ts_code','signal_date']).reset_index(drop=True)
        requests.to_parquet(output/'control-requests.parquet',index=False)
        control_tasks=dict(tuple(requests.groupby('ts_code',sort=False)))
        con.read_parquet([str(parent/p['path']) for p in pm['event_parts']]).create_view('parent')
        old=con.execute('SELECT * FROM parent WHERE "group"=\'cash\' AND policy=?',[BASE]).df()
        old['signal_date']=pd.to_datetime(old.signal_date).dt.date
        old={(r['cohort'],r['ts_code'],r['signal_date']):r for r in old.to_dict('records')}
        actions=pd.read_parquet(bundle/'actions.parquet');action_map=dict(tuple(actions.groupby('ts_code',sort=False)))
        master=pd.read_parquet(bundle/'master.parquet')
        delist={r.ts_code:None if pd.isna(r.delist_date) else pd.Timestamp(r.delist_date).date() for r in master.itertuples(index=False)}
        calendar=[pd.Timestamp(d).date() for d in source['calendar']]
        for index,part in enumerate(source['parts']):
            frame=pd.read_parquet(bundle/part['path'])
            for root,piece in [(exits,em['feature_parts'][index]),(inputs,im['atr_parts'][index])]:
                assert sha256_file(root/piece['path'])==piece['sha256']
                frame=frame.merge(pd.read_parquet(root/piece['path']),on=['ts_code','trade_date'],validate='one_to_one')
            frame['trade_date']=pd.to_datetime(frame.trade_date).dt.date
            target_rows,control_rows=[],[]
            for code,stock in frame.groupby('ts_code',sort=True):
                if code not in tasks and code not in control_tasks:continue
                replay=TailReplay(stock,calendar,action_map.get(code),delist_date=delist.get(code))
                quotes={calendar[i]:bar for i,bar in replay.bars.items()}
                cache={}
                # Shared outcome computation only; no conditional selection on returns.
                def event(day,policy):
                    key=(day,policy)
                    if key not in cache:
                        value=replay.event_policy(day,policy);audit_event(value,quotes);cache[key]=value
                    return cache[key]
                for task in tasks.get(code,pd.DataFrame()).itertuples(index=False):
                    for policy in POLICIES:
                        result=event(task.signal_date,policy)
                        expected=old[task.cohort,code,task.signal_date]
                        entry=None if pd.isna(task.entry_date) else pd.Timestamp(task.entry_date).date()
                        assert result['entry_date']==entry and result['entry_quantity']==task.entry_quantity
                        if policy==BASE:assert_parity(result,expected)
                        target_rows.append(dict(cohort=task.cohort,group='cash',**result))
                for task in control_tasks.get(code,pd.DataFrame()).itertuples(index=False):
                    for policy in POLICIES:control_rows.append(event(task.signal_date,policy))
            for kind,rows,prefix in [('target_parts',target_rows,'targets'),('control_parts',control_rows,'controls')]:
                if rows:
                    path=output/f'{prefix}-{index:04d}.parquet';pd.DataFrame(rows).to_parquet(path,index=False)
                    m[kind].append(dict(path=path.name,rows=len(rows),sha256=sha256_file(path)))
            _write_json(output/'manifest.json',m)
            if (index+1)%5==0:print(json.dumps(dict(phase='tail_events',parts=index+1,
                targets=sum(p['rows'] for p in m['target_parts']),controls=sum(p['rows'] for p in m['control_parts']))),flush=True)
        targets=pd.concat([pd.read_parquet(output/p['path']) for p in m['target_parts']],ignore_index=True)
        controls=pd.concat([pd.read_parquet(output/p['path']) for p in m['control_parts']],ignore_index=True)
        for frame in (targets,controls):frame['signal_date']=pd.to_datetime(frame.signal_date).dt.date
        assert len(targets)==len(cohort)*4 and len(controls)==len(requests)*4
        summary,annual,paired,family=analyze(targets,matches,controls,[d for d in calendar if str(d)<=im['evaluation_signal_end']],
            pd.read_csv(parent/'global-testing-family.csv'))
        summary.to_csv(output/'summary.csv',index=False);annual.to_csv(output/'annual.csv',index=False)
        family.to_csv(output/'global-testing-family.csv',index=False);paired.to_parquet(output/'paired-events.parquet',index=False)
        for name,digest in identities.items():assert sha256_file(Path(name))==digest,name
        names=('summary.csv','annual.csv','global-testing-family.csv','paired-events.parquet','control-requests.parquet')
        m.update(status='complete',phase='complete',elapsed_seconds=round(time.monotonic()-started,3),
            target_events=len(targets),control_events=len(controls),candidate_passes=int(summary.candidate_pass.sum()),
            output_hashes={n:sha256_file(output/n) for n in names})
        _write_json(output/'manifest.json',m);return m
    except Exception as error:
        m.update(status='failed',error=f'{type(error).__name__}: {error}');_write_json(output/'manifest.json',m);raise
    finally:con.close()


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,default=OUTPUT/'tail-entry-v1')
    m=run(parser.parse_args().output)
    print(json.dumps({k:m[k] for k in ('status','target_events','control_events','candidate_passes','elapsed_seconds')}),flush=True)
