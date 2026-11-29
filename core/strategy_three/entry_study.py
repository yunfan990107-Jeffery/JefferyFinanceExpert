"""Frozen cash/value x market ablation, true signal dedup and locked peers."""
from pathlib import Path
import argparse
import json
import time

import duckdb
import numpy as np
import pandas as pd

from core.strategy_three.controls import _manifest_parts
from core.strategy_three.entry_context import COHORTS, GROUPS, cash_context, market_context, group_mask, match_controls
from core.strategy_three.exit_audit import audit_event
from core.strategy_three.exit_study import point
from core.strategy_three.profit_rules import ProfitReplay
from core.strategy_three.replay_kernel_v2 import ReplayKernel
from core.strategy_three.study import OUTPUT, metrics
from core.strategy_two.analysis import block_interval, holm
from core.strategy_two.inputs import ROOT, sha256_file, _write_json

POLICIES = ('fixed20','pure_flight60')
KEYS = ['cohort','group','policy','ts_code','signal_date']


def replay_signals(replay, frame, cohort, group, policy, cutoff):
    mask = frame[COHORTS[cohort]].fillna(False) & group_mask(frame,group) & frame.trade_date.le(cutoff)
    days = frame.loc[mask,'trade_date']
    events, skipped, busy = [], 0, -1
    for day in days:
        if replay.day_index[day] < busy:
            skipped += 1
            continue
        event = replay.event_policy(day,policy)
        events.append(dict(cohort=cohort,group=group,**event))
        if event['entry_date'] is not None:
            busy = event['exit_index'] if event['exit_index'] is not None else len(replay.calendar)
    return events, dict(raw_signals=len(days), held_skips=skipped, attempts=len(events))


def pair_events(targets, links, controls):
    if targets.duplicated(KEYS).any() or controls.duplicated(['ts_code','signal_date','policy']).any():
        raise ValueError('duplicate target or control labels')
    work = targets.merge(links.rename(columns={'trade_date':'signal_date'}),
        on=['cohort','group','ts_code','signal_date'], how='left', validate='many_to_one')
    work['matched'] = work.matched.fillna(False).astype(bool)
    c = controls.copy()
    for slip in (10,20):
        work[f'point_{slip}'] = point(work,slip)
        c[f'control_{slip}'] = point(c,slip)
    flags = ['ca_approx','holding_anomaly','unmodeled_action']
    c['dirty_control'] = c.reindex(columns=flags,fill_value=False).fillna(False).any(axis=1)
    c['open_control'] = c.status.str.startswith('open')
    for i in range(3):
        cols=['ts_code','signal_date','policy','control_10','control_20','dirty_control','open_control']
        peer=c[cols].rename(columns={'ts_code':f'control_{i}',
            **{f:f'c{i}_{f}' for f in cols if f not in ('ts_code','signal_date','policy')}})
        work=work.merge(peer,on=[f'control_{i}','signal_date','policy'],how='left',validate='many_to_one')
    for slip in (10,20):
        mean=work[[f'c{i}_control_{slip}' for i in range(3)]].mean(axis=1,skipna=False)
        work[f'control_{slip}']=mean.where(work.matched)
        work[f'increment_{slip}']=work[f'point_{slip}']-work[f'control_{slip}']
    dirty=work.reindex(columns=flags,fill_value=False).fillna(False).any(axis=1)
    dirty |= work[[f'c{i}_dirty_control' for i in range(3)]].fillna(True).any(axis=1)
    work['clean_pair']=~dirty & ~work.status.str.startswith('open') & ~work[[f'c{i}_open_control' for i in range(3)]].fillna(True).any(axis=1)
    work['clean_pair'] &= work.increment_10.notna()
    return work


def analyze(events,links,controls,calendar,previous_family):
    data=pair_events(events,links,controls)
    rows,annual=[],[]
    for cohort in COHORTS:
        for group in GROUPS:
            for policy in POLICIES:
                part=data.loc[data.cohort.eq(cohort)&data.group.eq(group)&data.policy.eq(policy)]
                stats=block_interval(part,calendar,seed=20261026)
                row=dict(cohort=cohort,group=group,policy=policy,**metrics(part),
                    paired_attempts=stats['n'],matching_coverage=stats['n']/len(part) if len(part) else 0.,
                    increment_10=stats['mean'],ci_low=stats['low'],ci_high=stats['high'],p_value=stats['p_value'],
                    increment_20=part.increment_20.mean(),
                    date_equal_net_10=part.groupby('signal_date').point_10.mean().mean(),
                    date_equal_increment_10=part.groupby('signal_date').increment_10.mean().mean(),
                    clean_increment_10=part.loc[part.clean_pair,'increment_10'].mean(),
                    positive_years_2021_2025=0)
                for year in range(2016,2027):
                    ys=part.loc[pd.to_datetime(part.signal_date).dt.year.eq(year)]
                    item=dict(cohort=cohort,group=group,policy=policy,year=year,**metrics(ys))
                    annual.append(item)
                    row['positive_years_2021_2025']+=int(2021<=year<=2025 and (item['mean_net_10'] or 0)>0)
                rows.append(row)
    if len(previous_family)!=34:
        raise ValueError('prior 34 tests required')
    family=previous_family[['cohort','policy','p_value']].to_dict('records')
    for row in rows:
        family.append(dict(cohort=row['cohort'],policy=f"entry_{row['group']}_{row['policy']}",p_value=row['p_value']))
    for record,p in zip(family,holm([r['p_value'] for r in family],family_size=50)):
        record['global_holm_50']=p
    local=holm([r['p_value'] for r in rows],family_size=16)
    for row,record,p in zip(rows,family[-16:],local):
        row.update(holm_16=p,global_holm_50=record['global_holm_50'])
        row['candidate_pass']=bool((row['win_rate'] or 0)>=.55 and (row['mean_net_10'] or 0)>=.02
            and (row['profit_factor'] or 0)>=1.5 and (row['mean_net_20'] or 0)>0
            and row['closed_trades']>=500 and row['signal_days']>=100 and row['positive_years_2021_2025']>=4
            and row['date_equal_net_10']>0 and row['matching_coverage']>=.8
            and (row['ci_low'] or 0)>0 and row['global_holm_50']<.05)
    return pd.DataFrame(rows),pd.DataFrame(annual),data,pd.DataFrame(family)


def run(output):
    output=Path(output).resolve()
    if output.exists():
        raise FileExistsError('fresh output required')
    bundle=ROOT/'data/strategy_three/2026-10-25-b1-v1'
    strict,exits=OUTPUT/'strict-b1-v1',OUTPUT/'exit-v1'
    prior=OUTPUT/'profit-isolation-v2'
    source=json.loads((bundle/'manifest.json').read_text(encoding='utf-8'))
    sm=json.loads((strict/'manifest.json').read_text(encoding='utf-8'))
    em=json.loads((exits/'manifest.json').read_text(encoding='utf-8'))
    pm=json.loads((prior/'manifest.json').read_text(encoding='utf-8'))
    assert all(m['status']=='complete' for m in (source,sm,em,pm))
    database=Path(source['source']);wal=Path(str(database)+'.wal')
    assert sha256_file(database)==source['source_sha256'] and not (wal.exists() and wal.stat().st_size)
    paths=_manifest_parts(bundle,source)
    identities=dict(pm['source_identities'])
    for name,digest in identities.items():
        assert sha256_file(Path(name))==digest,name
    for root,m,kind in ((strict,sm,'signal_parts'),(exits,em,'feature_parts')):
        for part in m[kind]:
            assert sha256_file(root/part['path'])==part['sha256'],part['path']
    own=[Path(__file__),Path(__file__).with_name('entry_context.py'),OUTPUT/'ENTRY-QUALITY-PROTOCOL.md',
         ROOT/'core/quant/research/financial_point_in_time.py',prior/'manifest.json',prior/'global-testing-family.csv']
    identities.update({str(p):sha256_file(p) for p in own})
    calendar=[pd.Timestamp(d).date() for d in source['calendar']]
    cutoff=pd.Timestamp(em['evaluation_signal_end']).date()
    output.mkdir(parents=True)
    manifest=dict(status='running',phase='inputs',source_bundle=str(bundle),source_database=str(database),
        source_sha256=source['source_sha256'],source_identities=identities,calendar=source['calendar'],
        evaluation_signal_end=str(cutoff),groups=GROUPS,cohorts=COHORTS,policies=POLICIES,
        context_parts=[],match_parts=[],event_parts=[],control_parts=[],counts=[],
        historical_exploratory=True,full_cost_resimulation_20bp=False,production_changed=False,goal_complete=False,
        duckdb_version=duckdb.__version__,matched_control_scope='same date/industry/gates, not full style neutral')
    _write_json(output/'manifest.json',manifest)
    start=time.monotonic();con=duckdb.connect()
    try:
        dbname=str(database).replace("'","''")
        con.execute(f"ATTACH '{dbname}' AS raw (READ_ONLY)")
        for table in ('raw_daily_valuation','raw_fina_indicator','raw_industry_member'):
            con.execute(f'CREATE VIEW {table} AS SELECT * FROM raw.{table}')
        con.read_parquet([str(p) for p in paths]).create_view('bars')
        con.read_parquet([str(strict/p['path']) for p in sm['signal_parts']]).create_view('strict_signals')
        rawmarket=con.execute('''SELECT trade_date,
            json_extract(payload_json,'$.above_ma20_ratio')::DOUBLE AS above_ma20_ratio,
            json_extract(payload_json,'$.above_ma60_ratio')::DOUBLE AS above_ma60_ratio,
            json_extract(payload_json,'$.advancer_ratio')::DOUBLE AS advancer_ratio
            FROM raw.market_state_daily WHERE universe_id='mainboard' AND feature_version='market.v1'
            ORDER BY trade_date''').df()
        market=market_context(rawmarket,calendar)
        market.to_parquet(output/'market.parquet',index=False)
        cover=[]
        for year in range(2016,2027):
            lo=pd.Timestamp(year,1,1).date();hi=min(pd.Timestamp(year,12,31).date(),calendar[-1])
            context=cash_context(con,lo,hi)
            target=output/f'context-{year}.parquet';context.to_parquet(target,index=False)
            manifest['context_parts'].append(dict(path=target.name,rows=len(context),sha256=sha256_file(target)))
            eligible=context.loc[context.eligible]
            cover.append(dict(year=year,rows=len(context),eligible=len(eligible),
                industry_known=int(eligible.industry.notna().sum()),pb_known=int(eligible.pb.gt(0).sum()),
                cash_known=int(eligible.q_ocf_to_sales.notna().sum()),fresh_financial=int(eligible.financial_age.le(550).sum()),
                cash_positive=int((eligible.q_ocf_to_sales.gt(0)&eligible.financial_age.le(550)).sum()),
                cash_hits=int(eligible.cash_hit.sum()),industry_size_min=eligible.industry_size.min(),
                industry_size_median=eligible.industry_size.median()))
            facts=con.execute('''SELECT b.ts_code,b.trade_date,b.is_entry_eligible,b.is_tradable,b.continuous_close,
                b.legacy_v2,s.strict_four FROM bars b JOIN strict_signals s USING(ts_code,trade_date)
                WHERE b.trade_date>=? AND b.trade_date<=?''',[lo,min(hi,cutoff)]).df()
            facts['trade_date']=pd.to_datetime(facts.trade_date).dt.date
            facts=facts.merge(context[['ts_code','trade_date','industry','cash_hit']],on=['ts_code','trade_date'],validate='one_to_one')
            facts=facts.merge(market[['trade_date','market_hit']],on='trade_date',validate='many_to_one')
            links=match_controls(facts)
            links['trade_date']=pd.to_datetime(links.trade_date).dt.date
            link=output/f'matches-{year}.parquet';links.to_parquet(link,index=False)
            manifest['match_parts'].append(dict(path=link.name,rows=len(links),sha256=sha256_file(link)))
            _write_json(output/'manifest.json',manifest)
            print(json.dumps(dict(phase='entry_inputs',year=year,rows=len(context),matches=len(links))),flush=True)
        pd.DataFrame(cover).to_csv(output/'coverage.csv',index=False)
        assert sha256_file(database)==source['source_sha256'] and not (wal.exists() and wal.stat().st_size)
        frozen=dict(source_identities=identities,context_parts=manifest['context_parts'],match_parts=manifest['match_parts'],
                    market_sha256=sha256_file(output/'market.parquet'),coverage_sha256=sha256_file(output/'coverage.csv'))
        _write_json(output/'input-freeze.json',frozen)
        manifest.update(input_freeze_sha256=sha256_file(output/'input-freeze.json'),phase='targets')
        _write_json(output/'manifest.json',manifest)
        con.read_parquet([str(output/p['path']) for p in manifest['context_parts']]).create_view('context')
        actions=pd.read_parquet(bundle/'actions.parquet');action_map=dict(tuple(actions.groupby('ts_code',sort=False)))
        master=pd.read_parquet(bundle/'master.parquet')
        delist={r.ts_code:None if pd.isna(r.delist_date) else pd.Timestamp(r.delist_date).date() for r in master.itertuples(index=False)}

        def load_frame(index,path):
            frame=pd.read_parquet(path)
            frame['trade_date']=pd.to_datetime(frame.trade_date).dt.date
            signals=pd.read_parquet(strict/sm['signal_parts'][index]['path'])[['ts_code','trade_date','strict_four']]
            signals['trade_date']=pd.to_datetime(signals.trade_date).dt.date
            cash=con.execute('SELECT ts_code,trade_date,cash_hit FROM context WHERE ts_code IN (SELECT unnest(?))',
                             [list(frame.ts_code.unique())]).df()
            cash['trade_date']=pd.to_datetime(cash.trade_date).dt.date
            features=pd.read_parquet(exits/em['feature_parts'][index]['path'])
            features['trade_date']=pd.to_datetime(features.trade_date).dt.date
            for add in (signals,cash,features):
                frame=frame.merge(add,on=['ts_code','trade_date'],how='left',validate='one_to_one')
            frame=frame.merge(market[['trade_date','market_hit','market_a','market_b']],on='trade_date',how='left',validate='many_to_one')
            assert not frame[['strict_four','cash_hit','market_hit','exit_bbi']].isna().any().any()
            return frame

        for index,path in enumerate(paths):
            frame=load_frame(index,path);rows=[]
            for code,stock in frame.groupby('ts_code',sort=True):
                engines={'fixed20':ReplayKernel(stock,calendar,action_map.get(code),delist_date=delist.get(code)),
                         'pure_flight60':ProfitReplay(stock,calendar,action_map.get(code),delist_date=delist.get(code))}
                quotes={calendar[i]:bar for i,bar in engines['fixed20'].bars.items()}
                for cohort in COHORTS:
                    for group in GROUPS:
                        for policy,replay in engines.items():
                            events,counts=replay_signals(replay,stock,cohort,group,policy,cutoff)
                            manifest['counts'].append(dict(ts_code=code,cohort=cohort,group=group,policy=policy,**counts))
                            for event in events:
                                audit_event(event,quotes)
                                si=replay.day_index[event['signal_date']]
                                event.update(market_a=bool(replay.bars[si]['market_a']),market_b=bool(replay.bars[si]['market_b']))
                            rows.extend(events)
            if rows:
                target=output/f'targets-{index:04d}.parquet';pd.DataFrame(rows).to_parquet(target,index=False)
                manifest['event_parts'].append(dict(path=target.name,rows=len(rows),sha256=sha256_file(target)))
            print(json.dumps(dict(phase='entry_targets',parts=index+1,events=sum(p['rows'] for p in manifest['event_parts']))),flush=True)
        events=pd.concat([pd.read_parquet(output/p['path']) for p in manifest['event_parts']],ignore_index=True)
        events['signal_date']=pd.to_datetime(events.signal_date).dt.date
        links=pd.concat([pd.read_parquet(output/p['path']) for p in manifest['match_parts']],ignore_index=True)
        links['trade_date']=pd.to_datetime(links.trade_date).dt.date
        actual=events[KEYS].merge(links.rename(columns={'trade_date':'signal_date'}),
            on=['cohort','group','ts_code','signal_date'],how='left',validate='many_to_one')
        assert actual.matched.notna().all()
        requests=actual.loc[actual.matched].melt(id_vars=['signal_date','policy'],
            value_vars=['control_0','control_1','control_2'],value_name='ts_code')[['ts_code','signal_date','policy']].dropna().drop_duplicates()
        requests=requests.sort_values(['ts_code','signal_date','policy']).reset_index(drop=True)
        requests.to_parquet(output/'control-requests.parquet',index=False)
        manifest.update(phase='controls',control_requests_sha256=sha256_file(output/'control-requests.parquet'))
        pd.DataFrame(manifest.pop('counts')).to_csv(output/'counts.csv',index=False)
        _write_json(output/'manifest.json',manifest)
        tasks=dict(tuple(requests.groupby('ts_code',sort=False)))
        for index,path in enumerate(paths):
            frame=load_frame(index,path);rows=[]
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
                manifest['control_parts'].append(dict(path=target.name,rows=len(rows),sha256=sha256_file(target)))
            _write_json(output/'manifest.json',manifest)
            print(json.dumps(dict(phase='entry_controls',parts=index+1,events=sum(p['rows'] for p in manifest['control_parts']))),flush=True)
        controls=pd.concat([pd.read_parquet(output/p['path']) for p in manifest['control_parts']],ignore_index=True)
        controls['signal_date']=pd.to_datetime(controls.signal_date).dt.date
        assert len(controls)==len(requests)
        summary,annual,paired,family=analyze(events,links,controls,[d for d in calendar if d<=cutoff],
            pd.read_csv(prior/'global-testing-family.csv'))
        summary.to_csv(output/'summary.csv',index=False);annual.to_csv(output/'annual.csv',index=False)
        family.to_csv(output/'global-testing-family.csv',index=False);paired.to_parquet(output/'paired-events.parquet',index=False)
        for name,digest in identities.items(): assert sha256_file(Path(name))==digest,name
        assert sha256_file(database)==source['source_sha256'] and not (wal.exists() and wal.stat().st_size)
        names=('market.parquet','coverage.csv','control-requests.parquet','counts.csv','summary.csv','annual.csv',
               'global-testing-family.csv','paired-events.parquet')
        manifest.update(status='complete',phase='complete',target_events=len(events),control_events=len(controls),
            candidate_passes=int(summary.candidate_pass.sum()),elapsed_seconds=round(time.monotonic()-start,3),
            output_hashes={n:sha256_file(output/n) for n in names})
        _write_json(output/'manifest.json',manifest)
        return manifest
    except Exception as error:
        manifest.update(status='failed',error=f'{type(error).__name__}: {error}')
        _write_json(output/'manifest.json',manifest);raise
    finally:
        con.close()


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,default=OUTPUT/'entry-quality-v1')
    result=run(parser.parse_args().output)
    print(json.dumps({k:result[k] for k in ('status','target_events','control_events','candidate_passes','elapsed_seconds')}),flush=True)
