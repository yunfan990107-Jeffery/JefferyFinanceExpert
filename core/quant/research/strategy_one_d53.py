"""D53 fixed anticipatory sector-event study; formal D23 stays frozen."""
from pathlib import Path
import json
import numpy as np
import pandas as pd
from core.quant.config import QuantSettings
from core.quant.data.repository import QuantRepository
from core.quant.research import strategy_one_d33_rank as r
from core.quant.research.calendar_statistics import calendar_bootstrap,holm_adjust
from core.quant.research.execution_budget_review import verify_archive
from core.quant.research.sector_prelaunch import POLICIES,build_features,extract_events
from core.quant.research.sector_launch_labels import build_labels

OUTPUT=Path('research/backtests/2026-10-18-d53-sector-prelaunch')
D52=Path('research/backtests/2026-10-18-d52-sector-cycle')
PERIODS=(('2016-2020',2016,2020),('2021-2024',2021,2024),('2025-2026',2025,2026))
METRICS=('excess20','excess60','launch60')


def match_controls(features,labels,events,policies=POLICIES):
    keys=['index_code','trade_date'];targets=labels.rename(columns={c:'future_'+c for c in labels if c not in keys})
    event_labels=events.merge(targets,on=keys,how='left',validate='many_to_one');parts=[]
    for policy in policies:
        current=event_labels.loc[event_labels.policy.eq(policy)].copy()
        controls=features.loc[features['eligible_'+policy].eq(True)&features[policy].eq(False),keys].merge(
            labels,on=keys,how='left',validate='one_to_one')
        for metric in METRICS:
            grouped=controls.groupby('trade_date')[metric]
            count=current.trade_date.map(grouped.count()).fillna(0).astype(int)
            mean=current.trade_date.map(grouped.mean()).where(count.ge(3))
            current['control_n_'+metric]=count
            current['control_'+metric]=mean
            current['delta_'+metric]=current['future_'+metric]-mean
        parts.append(current)
    nonempty=[p for p in parts if len(p)]
    return pd.concat(nonempty,ignore_index=True) if nonempty else parts[0]


def describe_events(events):
    rows=[]
    for policy in POLICIES:
        for name,lo,hi in PERIODS:
            g=events.loc[events.policy.eq(policy)&events.trade_date.dt.year.between(lo,hi)]
            good=g.loc[g.future_launch60.notna()]
            row=dict(policy=policy,period=name,events=len(g),mature60=len(good),
                paired60=int(g.delta_launch60.notna().sum()),success60=good.future_launch60.mean(),
                median_hit10=good.future_hit10_60.median(),mean_drawdown60=good.future_drawdown60.mean(),
                mean_favorable60=good.future_favorable60.mean(),mean_adverse60=good.future_adverse60.mean(),
                industries=g.index_code.nunique(),event_dates=g.trade_date.nunique())
            for h in (20,60):
                values=g['future_return'+str(h)].dropna()
                row.update({f'mean_return{h}':values.mean(),f'median_return{h}':values.median(),
                    f'q05_return{h}':values.quantile(.05),f'q95_return{h}':values.quantile(.95)})
            for metric in METRICS:
                paired=g.loc[g['delta_'+metric].notna()]
                row['delta_'+metric]=paired['delta_'+metric].mean()
                row['control_'+metric]=paired['control_'+metric].mean()
                row['matched_'+metric]=len(paired)
            rows.append(row)
    return pd.DataFrame(rows)


def comparison_intervals(events,calendar):
    rows=[]
    for policy in POLICIES:
        for metric in METRICS:
            g=events.loc[events.policy.eq(policy)&events['delta_'+metric].notna()]
            grouped=g.groupby('trade_date')['delta_'+metric]
            daily=grouped.mean();weights=grouped.count()
            for period,lo,hi in PERIODS:
                dates=calendar[(calendar.year>=lo)&(calendar.year<=hi)]
                rows.append(dict(policy=policy,metric=metric,period=period,
                    **calendar_bootstrap(daily.reindex(dates),dates,weights=weights.reindex(dates),
                        block_length=60,samples=1000,seed=7)))
    for row,p in zip(rows,holm_adjust([x['p_centered'] for x in rows])):
        row['holm_p']=p
    return pd.DataFrame(rows)


def observation_gates(summary,events):
    result={}
    for policy in POLICIES:
        parts=summary.loc[summary.policy.eq(policy)]
        recent=events.loc[events.policy.eq(policy)&events.trade_date.dt.year.ge(2021)]
        checks=dict(each_period_30=bool(parts.paired60.ge(30).all()),recent_100=bool(recent.delta_launch60.notna().sum()>=100),
            excess_not_negative=bool(parts.delta_excess60.ge(0).all()),success_not_negative=bool(parts.delta_launch60.ge(0).all()),
            recent_return20_positive=bool(recent.future_return20.mean()>0),recent_return60_positive=bool(recent.future_return60.mean()>0))
        result[policy]=dict(checks=checks,observation_candidate=all(checks.values()),formal_upgrade=False)
    return result


def run():
    if (OUTPUT/'manifest.json').exists():
        print('[D53] immutable archive',verify_archive(OUTPUT));return
    if (OUTPUT/'registry.json').exists():
        raise ValueError('preserve incomplete D53 attempt before restart')
    verify_archive(D52)
    daily=pd.read_parquet(D52/'daily_inputs.parquet');cycles=pd.read_parquet(D52/'sector_features.parquet')
    repo=QuantRepository(QuantSettings.from_env().db_path,read_only=True)
    try:
        if repo.data_version()!='20260929':
            raise ValueError('D53 breadth database version differs from frozen D52')
        breadth=repo.connection.execute("""SELECT index_code,trade_date,
            try_cast(json_extract_string(payload_json,'$.industry_above_ma20_ratio') AS DOUBLE) AS breadth20
            FROM industry_state_daily WHERE feature_version='industry.sw_l1.v1' AND universe_id='mainboard'
            AND trade_date BETWEEN DATE '2016-01-04' AND DATE '2026-08-27' ORDER BY index_code,trade_date""").df()
    finally:
        repo.close()
    if breadth.duplicated(['index_code','trade_date']).any():
        raise ValueError('D53 breadth duplicate')
    daily=daily.merge(breadth,on=['index_code','trade_date'],how='left',validate='one_to_one')
    breadth.to_parquet(OUTPUT/'breadth_inputs.parquet',index=False)
    code={str(Path(__file__).with_name(n)):r._sha256(Path(__file__).with_name(n)) for n in
        ('sector_prelaunch.py','sector_launch_labels.py','strategy_one_d53.py')}
    sources={str(p):r._sha256(p) for p in (D52/'manifest.json',D52/'daily_inputs.parquet',D52/'sector_features.parquet',
        Path('core/quant/research/calendar_statistics.py'))}
    r._write_json(OUTPUT/'registry.json',dict(spec=r._sha256(OUTPUT/'SPEC.md'),code=code,sources=sources,
        breadth_sha256=r._sha256(OUTPUT/'breadth_inputs.parquet'),policies=list(POLICIES),comparisons=54,
        period=['2016-01-04','2026-08-27'],formal='unchanged D23/v3',database_version='20260929'))
    features=build_features(daily,cycles);features.to_parquet(OUTPUT/'features.parquet',index=False)
    counts=[]
    for policy in POLICIES:
        flags=features[policy].eq(True)
        rising=flags & ~flags.groupby(features.index_code).shift(fill_value=False)
        counts.append(dict(policy=policy,eligible_dates=int(features['eligible_'+policy].sum()),
            raw_flag_dates=int(flags.sum()),rising_edges=int(rising.sum())))
    pd.DataFrame(counts).to_csv(OUTPUT/'signal_counts.csv',index=False)
    print('[D53] causal early signals built; labeling future paths',flush=True)
    labels=build_labels(daily);labels.to_parquet(OUTPUT/'future_labels.parquet',index=False)
    events=match_controls(features,labels,extract_events(features))
    events.to_parquet(OUTPUT/'events.parquet',index=False);events.to_csv(OUTPUT/'events.csv',index=False)
    summary=describe_events(events);summary.to_csv(OUTPUT/'summary.csv',index=False)
    calendar=pd.DatetimeIndex(sorted(daily.trade_date.unique()))
    comparison_intervals(events,calendar).to_csv(OUTPUT/'intervals.csv',index=False)
    gates=observation_gates(summary,events);r._write_json(OUTPUT/'observation_gates.json',gates)
    cases=[]
    for policy,g in events.groupby('policy'):
        for kind,part in [('high_excess',g.nlargest(3,'future_excess60')),('drawdown',g.nlargest(3,'future_drawdown60'))]:
            cases.append(part.assign(case=kind))
    if cases:
        pd.concat(cases,ignore_index=True).to_csv(OUTPUT/'cases.csv',index=False)
    r._write_json(OUTPUT/'run_status.json',dict(status='research_complete_awaiting_review',features=len(features),events=len(events),
        candidates=[p for p,v in gates.items() if v['observation_candidate']],production_upgrade=False))
    print('[D53] complete',len(events),'events; candidates',[p for p,v in gates.items() if v['observation_candidate']],flush=True)


if __name__=='__main__':
    run()
