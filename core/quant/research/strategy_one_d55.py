"""D55 fixed structure selections on the immutable D54 event mother sample."""
from pathlib import Path
import time
import numpy as np
import pandas as pd

from core.quant.research import strategy_one_d33_rank as r
from core.quant.research.calendar_statistics import calendar_bootstrap,holm_adjust
from core.quant.research.double5_sector import describe_group
from core.quant.research.execution_budget_review import verify_archive
from core.quant.research.restart_structure import (
    POLICIES,CONTRASTS,stock_features,sector_context,apply_policies,matched_contrasts,
)
from core.quant.research.strategy_one_d50 import read_json
from core.quant.research.strategy_one_d54 import OUTPUT as D54,D52,D53,PERIODS

OUTPUT=Path('research/backtests/2026-10-19-d55-restart-structure')
SECTOR_COLUMNS=['index_code','trade_date','ordinal','early_probe','price','return20','return60','ready120','w_ready']


def observation_gates(summary,intervals):
    result={}
    for policy in POLICIES:
        stats=summary.loc[summary.policy.eq(policy)&summary['sample'].eq('all_observations')&summary.period.ne('all')]
        comparisons=intervals.loc[intervals.contrast.eq(policy)]
        means=comparisons.loc[comparisons.metric.eq('mean')]
        recent=comparisons.loc[comparisons.period.ne('2016-2020')&comparisons.metric.isin(['mean','win'])]
        checks=dict(each_period_100=bool(len(stats)==3 and stats.mature.ge(100).all()),
            each_period_30_matched_dates=bool(len(means)==3 and means.observed_dates.ge(30).all()),
            all_directions_nonnegative=bool(len(comparisons)==9 and comparisons.estimate.ge(0).all()),
            positive_raw_mean_each_period=bool(len(stats)==3 and stats.mean_return.gt(0).all()),
            recent_positive_holm=bool((recent.estimate.gt(0)&recent.holm_p.lt(.05)).any()))
        if policy=='full':
            extra=intervals.loc[intervals.contrast.eq('full_vs_structure')]
            checks['aligned_sector_increment_nonnegative']=bool(len(extra)==9 and extra.estimate.ge(0).all())
        result[policy]=dict(checks=checks,observation_candidate=all(checks.values()),formal_upgrade=False)
    return result


def run():
    if (OUTPUT/'manifest.json').exists():
        print('[D55] sealed',verify_archive(OUTPUT));return
    if (OUTPUT/'registry.json').exists():
        raise ValueError('preserve incomplete D55 attempt before restart')
    started=time.perf_counter()
    for prior in (D52,D53,D54): verify_archive(prior)
    snapshots=read_json(D54/'snapshot_hashes.json')
    paths=[D54/'manifest.json',D54/'events.parquet',D54/'calendar.csv',D54/'snapshot_hashes.json',
        D53/'manifest.json',D53/'features.parquet',D52/'manifest.json',
        Path('core/quant/research/double5_sector.py'),Path('core/quant/research/calendar_statistics.py')]
    sources={str(p):r._sha256(p) for p in paths}
    sources.update(snapshots)
    code=[Path(__file__),Path(__file__).with_name('restart_structure.py')]
    r._write_json(OUTPUT/'registry.json',dict(spec_sha256=r._sha256(OUTPUT/'SPEC.md'),
        source_hashes=sources,code_hashes={str(p):r._sha256(p) for p in code},comparisons=63,
        formal='unchanged D23/v3',parent_events=281995,
        outcome='frozen D54 adjusted-price proxy; not reissued orders or account PnL'))
    e=pd.read_parquet(D54/'events.parquet')
    calendar=pd.DatetimeIndex(pd.read_csv(D54/'calendar.csv',parse_dates=['trade_date']).trade_date)
    keys=e[['ts_code','trade_date']].copy();parts=[]
    for i,path in enumerate(snapshots):
        quotes=pd.read_parquet(path,columns=['ts_code','trade_date','continuous_close','volume_shares'])
        subset=keys.loc[keys.ts_code.isin(quotes.ts_code.unique())]
        if len(subset): parts.append(stock_features(quotes,subset,calendar))
        print(f'[D55] stock structures {i+1}/{len(snapshots)} snapshots; '
              f'{sum(len(p) for p in parts):,} events; {time.perf_counter()-started:.0f}s',flush=True)
    stock=pd.concat(parts,ignore_index=True)
    if len(stock)!=len(e) or stock.duplicated(['ts_code','trade_date']).any():
        raise ValueError('D55 stock feature coverage')
    stock.to_parquet(OUTPUT/'stock_features.parquet',index=False,compression='zstd')
    sector=sector_context(pd.read_parquet(D53/'features.parquet',columns=SECTOR_COLUMNS))
    sector.to_parquet(OUTPUT/'sector_context.parquet',index=False,compression='zstd')
    panel=e.merge(stock,on=['ts_code','trade_date'],validate='one_to_one').merge(
        sector,on=['index_code','trade_date'],how='left',validate='many_to_one')
    panel=apply_policies(panel)
    panel[['ts_code','trade_date','index_code','ready',*POLICIES,'phase_aligned']].to_parquet(
        OUTPUT/'selection.parquet',index=False,compression='zstd')
    summary=[];yearly=[]
    for sample in ('all_observations','no_endpoint_obstacle'):
        base=panel if sample=='all_observations' else panel.loc[~panel.entry_obstacle&~panel.exit_obstacle]
        for period,lo,hi in (('all',2016,2026),*PERIODS):
            part=base.loc[base.trade_date.dt.year.between(lo,hi)]
            groups=[('mother',part),('eligible',part.loc[part.ready])]
            groups += [(p,part.loc[part[p]]) for p in POLICIES]
            for policy,g in groups:
                summary.append(dict(sample=sample,period=period,policy=policy,**describe_group(g)))
    summary=pd.DataFrame(summary);summary.to_csv(OUTPUT/'summary.csv',index=False)
    for year,g in panel.groupby(panel.trade_date.dt.year):
        for policy in ('eligible',*POLICIES):
            part=g.loc[g.ready if policy=='eligible' else g[policy]]
            yearly.append(dict(year=int(year),policy=policy,**describe_group(part)))
    pd.DataFrame(yearly).to_csv(OUTPUT/'yearly.csv',index=False)
    coverage=[]
    for year,g in panel.groupby(panel.trade_date.dt.year):
        coverage.append(dict(year=int(year),events=len(g),stock_ready=int(g.stock_ready.sum()),
            sector_ready=int(g.sector_ready.eq(True).sum()),common_ready=int(g.ready.sum()),
            **{p:int(g[p].sum()) for p in POLICIES},
            unaligned_full_components=int((g.probe_relative&g.pullback&~g.phase_aligned).sum())))
    pd.DataFrame(coverage).to_csv(OUTPUT/'coverage.csv',index=False)
    traces=matched_contrasts(panel)
    traces.to_parquet(OUTPUT/'daily_contrasts.parquet',index=False)
    intervals=[]
    for contrast in CONTRASTS:
        daily=traces.loc[traces.contrast.eq(contrast)].set_index('trade_date')
        for metric in ('mean','win','excess'):
            for period,lo,hi in PERIODS:
                dates=calendar[(calendar.year>=lo)&(calendar.year<=hi)]
                intervals.append(dict(contrast=contrast,metric=metric,period=period,
                    **calendar_bootstrap(daily[metric],dates,block_length=60,samples=1000,seed=7)))
    intervals=pd.DataFrame(intervals);intervals['holm_p']=holm_adjust(intervals.p_centered)
    intervals.to_csv(OUTPUT/'intervals.csv',index=False)
    gates=observation_gates(summary,intervals);r._write_json(OUTPUT/'observation_gates.json',gates)
    cases=[]
    fields=['ts_code','trade_date','index_code','entry_date','exit_date','prior_return20','prior_return60',
        'sector_prior20','sector_prior60','anchor_date','anchor_age','peak_date','trough_date','peak_age',
        'impulse_return','pullback_depth','volume_contraction','net_return','close_excess','drawdown',
        'entry_obstacle','exit_obstacle']
    for policy in POLICIES:
        g=panel.loc[panel[policy]&panel.net_return.notna()]
        cases.extend([g.nlargest(2,'net_return')[fields].assign(policy=policy,case='high_return'),
            g.nsmallest(2,'net_return')[fields].assign(policy=policy,case='low_return')])
    pd.concat(cases,ignore_index=True).to_csv(OUTPUT/'cases.csv',index=False)
    status=dict(status='research_complete_awaiting_review',events=len(e),eligible=int(panel.ready.sum()),
        selected={p:int(panel[p].sum()) for p in POLICIES},elapsed_seconds=time.perf_counter()-started,
        observation_candidates=[p for p,g in gates.items() if g['observation_candidate']],
        formal_strategy='unchanged D23/v3',production_upgrade=False,account_replays=0)
    r._write_json(OUTPUT/'run_status.json',status)
    print('[D55] complete',status,flush=True)


if __name__=='__main__':
    run()
