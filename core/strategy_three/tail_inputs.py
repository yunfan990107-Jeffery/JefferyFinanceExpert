"""Freeze cash B1 episodes, past-only ATR and stricter style-matched peers."""
from pathlib import Path
import json

import duckdb
import numpy as np
import pandas as pd

from core.strategy_three.controls import _manifest_parts
from core.strategy_three.study import OUTPUT
from core.strategy_three.tail_rules import with_atr
from core.strategy_two.inputs import ROOT,sha256_file,_write_json

FIELDS=['trend20','vol20','liquidity20']


def style_matches(universe,requests):
    rows=[]
    if universe.duplicated(['ts_code','trade_date']).any(): raise ValueError('duplicate style stock day')
    by_date=dict(tuple(universe.groupby('trade_date',sort=False)))
    for day,tasks in requests.groupby('signal_date',sort=True):
        raw=by_date.get(day,universe.iloc[:0])
        eligible=raw.cash_hit & raw.is_entry_eligible & raw.is_tradable
        eligible &= np.isfinite(raw[FIELDS].to_numpy(float)).all(axis=1)
        pool=raw.loc[eligible].sort_values('ts_code').reset_index(drop=True)
        ranks=pool[FIELDS].rank(method='average',pct=True).to_numpy(float)
        codes=pool.ts_code.to_numpy();mapping={c:i for i,c in enumerate(codes)}
        for task in tasks.sort_values(['cohort','ts_code']).itertuples(index=False):
            record=dict(cohort=task.cohort,group='cash',ts_code=task.ts_code,trade_date=day,
                matched=False,distance=np.nan,max_rank_gap=np.nan,**{f'control_{i}':None for i in range(3)})
            case=mapping.get(task.ts_code)
            if case is not None and pd.notna(pool.industry.iloc[case]) and pool.industry.iloc[case]!='':
                peers=np.flatnonzero(pool.industry.eq(pool.industry.iloc[case]).to_numpy() & ~pool.strict_four.to_numpy(bool))
                if len(peers)>=3:
                    dist=np.linalg.norm(ranks[peers]-ranks[case],axis=1)
                    chosen=peers[np.lexsort((codes[peers],dist))[:3]]
                    gap=float(np.abs(ranks[chosen]-ranks[case]).max())
                    record.update(distance=float(np.linalg.norm(ranks[chosen]-ranks[case],axis=1).max()),max_rank_gap=gap)
                    if gap<=.20+1e-12:
                        record.update(matched=True,**{f'control_{i}':codes[p] for i,p in enumerate(chosen)})
            rows.append(record)
    return pd.DataFrame(rows).sort_values(['cohort','ts_code','trade_date']).reset_index(drop=True)


def build(output):
    output=Path(output).resolve()
    if output.exists(): raise FileExistsError('fresh input directory required')
    parent=OUTPUT/'entry-quality-v2';bundle=ROOT/'data/strategy_three/2026-10-25-b1-v1'
    cache=ROOT/'data/strategy_two/2026-10-22-brick-v1';strict=OUTPUT/'strict-b1-v1';exits=OUTPUT/'exit-v1'
    pm=json.loads((parent/'manifest.json').read_text(encoding='utf-8'))
    source=json.loads((bundle/'manifest.json').read_text(encoding='utf-8'))
    cm=json.loads((cache/'manifest.json').read_text(encoding='utf-8'))
    sm=json.loads((strict/'manifest.json').read_text(encoding='utf-8'))
    em=json.loads((exits/'manifest.json').read_text(encoding='utf-8'))
    assert all(m['status']=='complete' for m in (pm,source,cm,sm,em))
    assert cm['source_sha256']==source['source_sha256']
    identities=dict(pm['source_identities'])
    for name,digest in identities.items(): assert sha256_file(Path(name))==digest,name
    for name,digest in pm['output_hashes'].items(): assert sha256_file(parent/name)==digest,name
    for p in pm['event_parts']:assert sha256_file(parent/p['path'])==p['sha256'],p['path']
    for name,digest in source['snapshot_hashes'].items():assert sha256_file(bundle/name)==digest,name
    for p in [parent/'manifest.json',parent/'global-testing-family.csv',cache/'manifest.json',
              OUTPUT/'TAIL-ENTRY-PROTOCOL.md',Path(__file__),Path(__file__).with_name('tail_rules.py')]:
        identities[str(p)]=sha256_file(p)
    paths=_manifest_parts(bundle,source);oldpaths=_manifest_parts(cache,cm)
    for root,m,kind in [(parent,pm,'context_parts'),(strict,sm,'signal_parts'),(exits,em,'history_parts'),(exits,em,'feature_parts')]:
        for part in m[kind]: assert sha256_file(root/part['path'])==part['sha256'],part['path']
    output.mkdir(parents=True);con=duckdb.connect()
    m=dict(status='running',source_bundle=str(bundle),style_bundle=str(cache),parent_run=str(parent),
        source_identities=identities,source_sha256=source['source_sha256'],calendar=source['calendar'],
        evaluation_signal_end=pm['evaluation_signal_end'],atr_parts=[],style_parts=[],goal_complete=False)
    _write_json(output/'manifest.json',m)
    try:
        con.read_parquet([str(parent/p['path']) for p in pm['event_parts']]).create_view('prior_events')
        cohort=con.execute('''SELECT cohort,ts_code,signal_date,entry_date,entry_quantity FROM prior_events
            WHERE "group"='cash' AND policy='pure_flight60' ORDER BY cohort,ts_code,signal_date''').df()
        for field in ('signal_date','entry_date'):cohort[field]=pd.to_datetime(cohort[field]).dt.date
        assert not cohort.duplicated(['cohort','ts_code','signal_date']).any()
        cohort.to_parquet(output/'cohort.parquet',index=False)
        con.register('requests',cohort)
        con.read_parquet(paths).create_view('bars');con.read_parquet(oldpaths).create_view('old')
        con.read_parquet([str(strict/p['path']) for p in sm['signal_parts']]).create_view('signals')
        con.read_parquet([str(parent/p['path']) for p in pm['context_parts']]).create_view('context')
        assert con.execute('''SELECT count(*) FROM bars b FULL JOIN old o USING(ts_code,trade_date)
            WHERE b.ts_code IS NULL OR o.ts_code IS NULL OR b.close IS DISTINCT FROM o.close
            OR b.continuous_close IS DISTINCT FROM o.continuous_close
            OR b.research_eligible IS DISTINCT FROM o.research_eligible''').fetchone()[0]==0
        links=[]
        for year in range(2016,2027):
            tasks=cohort.loc[pd.to_datetime(cohort.signal_date).dt.year.eq(year)]
            if tasks.empty:continue
            pool=con.execute('''SELECT b.ts_code,b.trade_date,b.is_entry_eligible,b.is_tradable,b.research_eligible,
                s.strict_four,c.cash_hit,c.industry,o.trend20,o.vol20,o.liquidity20
                FROM bars b JOIN old o USING(ts_code,trade_date) JOIN signals s USING(ts_code,trade_date)
                JOIN context c USING(ts_code,trade_date)
                WHERE c.cash_hit AND year(b.trade_date)=? AND b.trade_date IN (SELECT signal_date FROM requests)''',[year]).df()
            pool['trade_date']=pd.to_datetime(pool.trade_date).dt.date
            path=output/f'style-{year}.parquet';pool.to_parquet(path,index=False)
            m['style_parts'].append(dict(path=path.name,rows=len(pool),sha256=sha256_file(path)))
            links.append(style_matches(pool,tasks))
            print(json.dumps(dict(phase='tail_matching',year=year,targets=len(tasks))),flush=True)
        matches=pd.concat(links,ignore_index=True)
        matches.to_parquet(output/'matches.parquet',index=False)
        for index,path in enumerate(paths):
            frame=pd.read_parquet(path);history=pd.read_parquet(exits/em['history_parts'][index]['path'])
            by_code=dict(tuple(history.groupby('ts_code',sort=False)));pieces=[]
            for code,stock in frame.groupby('ts_code',sort=True):
                enriched=with_atr(stock,by_code.get(code,history.iloc[:0]))
                pieces.append(enriched[['ts_code','trade_date','prior_atr20']])
            target=output/f'atr-{index:04d}.parquet';pd.concat(pieces,ignore_index=True).to_parquet(target,index=False)
            m['atr_parts'].append(dict(path=target.name,sha256=sha256_file(target)))
            if (index+1)%10==0:print(json.dumps(dict(phase='tail_atr',parts=index+1)),flush=True)
        for name,digest in identities.items():assert sha256_file(Path(name))==digest,name
        m.update(status='complete',cohort_counts=cohort.groupby('cohort').size().to_dict(),
            matching_coverage=matches.groupby('cohort').matched.mean().to_dict(),
            output_hashes={n:sha256_file(output/n) for n in ('cohort.parquet','matches.parquet')})
        _write_json(output/'manifest.json',m);return m
    except Exception as error:
        m.update(status='failed',error=f'{type(error).__name__}: {error}');_write_json(output/'manifest.json',m);raise
    finally:con.close()
