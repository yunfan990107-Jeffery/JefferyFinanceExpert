"""D55 independent primitive-window and full selection/inference verification."""
from pathlib import Path
import argparse
import xml.etree.ElementTree as ET
import numpy as np
import pandas as pd

from core.quant.research import strategy_one_d33_rank as r
from core.quant.research.calendar_statistics import calendar_bootstrap,holm_adjust
from core.quant.research.execution_budget_review import verify_archive
from core.quant.research.restart_structure import POLICIES,CONTRASTS
from core.quant.research.strategy_one_d50 import read_json
from core.quant.research.strategy_one_d55 import OUTPUT,D54,D53,PERIODS,SECTOR_COLUMNS


def audit_stock_features(quotes,saved,calendar):
    dates=pd.DatetimeIndex(calendar);groups={c:g for c,g in saved.groupby('ts_code')};checked=0
    numeric=['prior_return20','prior_return60','signal_return','peak_age','pullback_days','impulse_return',
        'pullback_depth','volume_contraction','advance_up_volume','advance_down_volume']
    for code,raw in quotes.groupby('ts_code'):
        part=groups.get(code)
        if part is None:continue
        g=raw.assign(trade_date=pd.to_datetime(raw.trade_date)).set_index('trade_date').reindex(dates)
        c=g.continuous_close.to_numpy(float);v=g.volume_shares.to_numpy(float)
        for x in part.itertuples():
            t=dates.get_indexer([x.trade_date])[0]
            window=np.c_[c[max(t-61,0):t+1],v[max(t-61,0):t+1]]
            ready=t>=61 and bool(np.isfinite(window).all() and (window>0).all())
            if bool(x.stock_ready)!=ready:raise ValueError('stock readiness '+code)
            if not ready:
                if x.pullback or x.previous_above_ma20 or pd.notna(x.peak_date) or pd.notna(x.trough_date):
                    raise ValueError('stock unknown converted to structure')
                if any(pd.notna(getattr(x,k)) for k in numeric):raise ValueError('stock missing primitive')
                checked+=1;continue
            _,p=max((float(c[k]),k) for k in range(t-20,t))
            _,negative_low=min((float(c[k]),-k) for k in range(p-20,p))
            low=-negative_low
            advance=list(range(low+1,p+1));pull=list(range(p+1,t))
            up=sum(float(v[k]) for k in advance if c[k]>c[k-1])
            down=sum(float(v[k]) for k in advance if c[k]<c[k-1])
            contraction=(sum(float(v[k]) for k in pull)/len(pull)
                /(sum(float(v[k]) for k in advance)/len(advance)) if pull else np.nan)
            impulse=c[p]/c[low]-1;depth=1-c[t-1]/c[p];change=c[t]/c[t-1]-1
            previous_above=bool(c[t-1]>np.mean(c[t-20:t]))
            expected=[c[t-1]/c[t-21]-1,c[t-1]/c[t-61]-1,change,t-p,t-p-1,
                impulse,depth,contraction,up,down]
            if not np.allclose([getattr(x,k) for k in numeric],expected,equal_nan=True,rtol=1e-10,atol=1e-11):
                raise ValueError('stock primitive window '+code)
            pattern=bool(3<=t-p<=9 and impulse>=.10 and .03<=depth<=.12 and contraction<=.8
                and up>down and previous_above and 0<change<=.05)
            if (x.peak_date!=dates[p] or x.trough_date!=dates[low]
                or bool(x.previous_above_ma20)!=previous_above or bool(x.pullback)!=pattern):
                raise ValueError('stock phase/pullback '+code)
            checked+=1
    return checked


def audit_sector_context(inputs,saved):
    checked=0
    for code,g in inputs.sort_values(['index_code','trade_date']).groupby('index_code'):
        g=g.reset_index(drop=True);actual=saved.loc[saved.index_code.eq(code)].set_index('trade_date')
        last=-100000;previous=False
        for t,x in enumerate(g.itertuples()):
            if x.early_probe and not previous and t-last>=60:last=t
            previous=bool(x.early_probe)
            day=pd.Timestamp(x.trade_date);row=actual.loc[day]
            known=(x.ready120 and x.w_ready and pd.notna(x.price) and pd.notna(x.return20)
                and pd.notna(x.return60) and t>0 and pd.notna(g.return20.iloc[t-1]) and pd.notna(g.return60.iloc[t-1]))
            anchored=last>=0;anchor=pd.Timestamp(g.trade_date.iloc[last]) if anchored else pd.NaT
            age=t-last if anchored else np.nan
            ma=np.mean(g.price.iloc[t-19:t+1]) if t>=19 else np.nan
            signal=bool(known and anchored and 1<=age<=20 and x.price>ma and x.return20<=.10 and x.return60<=.20)
            if bool(row.sector_ready)!=bool(known) or bool(row.sector_probe)!=signal:
                raise ValueError('sector context readiness/probe')
            if not ((pd.isna(anchor) and pd.isna(row.anchor_date)) or anchor==row.anchor_date):
                raise ValueError('sector anchor date')
            values=[age,g.return20.iloc[t-1] if t else np.nan,g.return60.iloc[t-1] if t else np.nan]
            if not np.allclose([row.anchor_age,row.sector_prior20,row.sector_prior60],values,equal_nan=True,atol=1e-12):
                raise ValueError('sector past-only returns/age')
            checked+=1
    if checked!=len(saved):raise ValueError('sector context coverage')
    return checked


def review():
    if (OUTPUT/'manifest.json').exists():
        print('[D55 review] sealed',verify_archive(OUTPUT));return
    registry=read_json(OUTPUT/'registry.json')
    for path,digest in dict(registry['source_hashes'],**registry['code_hashes']).items():
        if r._sha256(Path(path))!=digest:raise ValueError('D55 source/code drift '+path)
    if r._sha256(OUTPUT/'SPEC.md')!=registry['spec_sha256']:raise ValueError('D55 spec drift')
    verify_archive(D54);verify_archive(D53)
    e=pd.read_parquet(D54/'events.parquet');stock=pd.read_parquet(OUTPUT/'stock_features.parquet')
    keys=['ts_code','trade_date']
    pd.testing.assert_frame_equal(e[keys].sort_values(keys).reset_index(drop=True),
        stock[keys].sort_values(keys).reset_index(drop=True))
    calendar=pd.DatetimeIndex(pd.read_csv(D54/'calendar.csv',parse_dates=['trade_date']).trade_date)
    checked=0
    for path in read_json(D54/'snapshot_hashes.json'):
        quotes=pd.read_parquet(path,columns=['ts_code','trade_date','continuous_close','volume_shares'])
        checked+=audit_stock_features(quotes,stock.loc[stock.ts_code.isin(quotes.ts_code.unique())],calendar)
    if checked!=len(e):raise ValueError('D55 stock coverage')
    print('[D55 review] all stock primitives checked',checked,flush=True)
    sector=pd.read_parquet(OUTPUT/'sector_context.parquet')
    industry_count=audit_sector_context(pd.read_parquet(D53/'features.parquet',columns=SECTOR_COLUMNS),sector)
    p=e.merge(stock,on=keys,validate='one_to_one').merge(sector,on=['index_code','trade_date'],how='left',validate='many_to_one')
    ready=p.stock_ready.eq(True)&p.sector_ready.eq(True)
    relative=ready&p.prior_return20.gt(p.sector_prior20)&p.prior_return60.gt(p.sector_prior60)
    pullback=ready&p.pullback.eq(True);probe=ready&p.sector_probe.eq(True)
    aligned=p.peak_date.ge(p.anchor_date)&p.anchor_date.notna()
    flags=dict(relative_strength=relative,pullback=pullback,relative_pullback=relative&pullback,
        sector_probe=probe,probe_relative=probe&relative,full=probe&relative&pullback&aligned)
    selected=pd.read_parquet(OUTPUT/'selection.parquet').set_index(keys).reindex(pd.MultiIndex.from_frame(p[keys]))
    for name,values in dict(flags,ready=ready,phase_aligned=aligned).items():
        if not np.array_equal(selected[name],values):raise ValueError('D55 policy '+name)
    p['ready']=ready
    for name,values in flags.items():p[name]=values
    p['mean']=p.net_return;p['win']=p.net_return.gt(0).astype(float).where(p.net_return.notna());p['excess']=p.close_excess
    traces=pd.read_parquet(OUTPUT/'daily_contrasts.parquet')
    intervals=pd.read_csv(OUTPUT/'intervals.csv',float_precision='round_trip')
    for contrast in CONTRASTS:
        key='full' if contrast=='full_vs_structure' else contrast
        masks={'high':ready&flags[key],'low':ready&~flags[key]}
        if contrast=='full_vs_structure':masks['low'] &= flags['relative_pullback']
        saved_trace=traces.loc[traces.contrast.eq(contrast)].set_index('trade_date')
        for metric in ('mean','win','excess'):
            grouped={}
            for side,mask in masks.items():
                industry=p.loc[mask].groupby(['trade_date','index_code'])[metric].mean()
                grouped[side]=industry.groupby('trade_date')
                count=grouped[side].count().reindex(saved_trace.index).fillna(0)
                if not np.array_equal(saved_trace[f'{side}_n_{metric}'],count):raise ValueError('D55 matched coverage')
            h,l=grouped['high'],grouped['low']
            delta=(h.mean()-l.mean()).where(h.count().ge(3)&l.count().ge(3))
            if not np.allclose(saved_trace[metric],delta.reindex(saved_trace.index),equal_nan=True,atol=1e-12):
                raise ValueError('D55 industry/day weighting')
            for period,lo,hi in PERIODS:
                dates=calendar[(calendar.year>=lo)&(calendar.year<=hi)]
                expected=calendar_bootstrap(delta,dates,block_length=60,samples=1000,seed=7)
                row=intervals.loc[intervals.contrast.eq(contrast)&intervals.metric.eq(metric)&intervals.period.eq(period)].iloc[0]
                for field in ('estimate','lower','upper','p_centered'):
                    value=expected[field] if expected[field] is not None else np.nan
                    if not np.isclose(row[field],value,equal_nan=True,atol=1e-12):raise ValueError('D55 bootstrap')
    if len(intervals)!=63 or not np.allclose(intervals.holm_p,holm_adjust(intervals.p_centered),equal_nan=True,atol=1e-12):
        raise ValueError('D55 Holm63')
    summary=pd.read_csv(OUTPUT/'summary.csv',float_precision='round_trip')
    for row in summary.itertuples():
        part=p if row.sample=='all_observations' else p.loc[~p.entry_obstacle&~p.exit_obstacle]
        if row.period!='all':
            _,lo,hi=next(x for x in PERIODS if x[0]==row.period)
            part=part.loc[part.trade_date.dt.year.between(lo,hi)]
        if row.policy=='eligible':part=part.loc[part.ready]
        elif row.policy!='mother':part=part.loc[part[row.policy]]
        returns=part.net_return.dropna()
        if row.events!=len(part) or row.mature!=len(returns):raise ValueError('D55 summary counts')
        values=dict(win_rate=returns.gt(0).mean(),mean_return=returns.mean(),median_return=returns.median(),
            close_excess=part.close_excess.mean(),mean_drawdown=part.drawdown.mean())
        if any(not np.isclose(getattr(row,k),v,equal_nan=True,atol=1e-12) for k,v in values.items()):
            raise ValueError('D55 summary arithmetic')
    gates=read_json(OUTPUT/'observation_gates.json')
    for policy in POLICIES:
        stats=summary.loc[summary.policy.eq(policy)&summary['sample'].eq('all_observations')&summary.period.ne('all')]
        table=intervals.loc[intervals.contrast.eq(policy)];means=table.loc[table.metric.eq('mean')]
        recent=table.loc[table.period.ne('2016-2020')&table.metric.isin(['mean','win'])]
        checks=dict(each_period_100=bool(len(stats)==3 and stats.mature.ge(100).all()),
            each_period_30_matched_dates=bool(len(means)==3 and means.observed_dates.ge(30).all()),
            all_directions_nonnegative=bool(len(table)==9 and table.estimate.ge(0).all()),
            positive_raw_mean_each_period=bool(len(stats)==3 and stats.mean_return.gt(0).all()),
            recent_positive_holm=bool((recent.estimate.gt(0)&recent.holm_p.lt(.05)).any()))
        if policy=='full':
            extra=intervals.loc[intervals.contrast.eq('full_vs_structure')]
            checks['aligned_sector_increment_nonnegative']=bool(len(extra)==9 and extra.estimate.ge(0).all())
        if gates[policy]['checks']!=checks or gates[policy]['observation_candidate']!=all(checks.values()) or gates[policy]['formal_upgrade']:
            raise ValueError('D55 observation gates')
    status=read_json(OUTPUT/'run_status.json');status['status']='independent_review_passed'
    r._write_json(OUTPUT/'run_status.json',status)
    r._write_json(OUTPUT/'independent_review.json',dict(status='passed',all_stock_events=checked,
        all_sector_dates=industry_count,comparisons=63,review_sha256=r._sha256(Path(__file__)),
        method='separate primitive price/volume windows; anchors; all policy/matching/statistics checks'))
    print('[D55 review] passed',checked,industry_count,'63 comparisons',flush=True)


def seal():
    if (OUTPUT/'manifest.json').exists():
        print('[D55] sealed',verify_archive(OUTPUT));return
    review()
    suites=list(ET.parse(OUTPUT/'regression.xml').getroot().iter('testsuite'))
    if not suites or any(int(s.get('failures',0))+int(s.get('errors',0)) for s in suites):
        raise ValueError('D55 regression failed')
    report=Path('docs/quant/strategies/strategy-01-double5-cash-value-breadth/restart-structure-findings-2026-10-19.md')
    if not report.is_file() or not (OUTPUT/'README.md').is_file():raise ValueError('D55 report missing')
    registry=read_json(OUTPUT/'registry.json');sources=dict(registry['source_hashes'])
    for p in (report,Path('tests/quant/research/test_restart_structure.py')):sources[str(p)]=r._sha256(p)
    outputs={};invalid={}
    for p in OUTPUT.rglob('*'):
        if p.is_file() and p!=OUTPUT/'manifest.json':
            key=p.relative_to(OUTPUT).as_posix()
            (invalid if key.startswith('invalid_attempts/') else outputs)[key]=r._sha256(p)
    r._write_json(OUTPUT/'manifest.json',dict(status='completed_exploratory_no_upgrade',formal_strategy='unchanged D23/v3',
        source_hashes=sources,code_hashes=dict(registry['code_hashes'],**{str(Path(__file__)):r._sha256(Path(__file__))}),
        output_hashes=outputs,invalid_attempt_hashes=invalid,regression_tests=sum(int(s.get('tests',0)) for s in suites),
        account_replays=0,boundary='fixed D54 mother-sample selections; adjusted-price proxy, not executable strategy; seen history'))
    print('[D55] sealed',verify_archive(OUTPUT),flush=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--seal',action='store_true')
    seal() if parser.parse_args().seal else review()
