"""D45 preregistered signal-reliability screen; accounts require a saved gate."""
from pathlib import Path
import json
import numpy as np
import pandas as pd
from core.quant.research import strategy_one_d33_rank as r
from core.quant.research.signal_reliability import history_features,reliability_scores
from core.quant.research.strategy_one_d44 import D42

OUTPUT=Path('research/backtests/2026-10-17-d45-signal-reliability')
SOURCE=Path('research/backtests/2026-10-10-d33-executable-labels')
PERIODS=[('full',2016,2026),('2021-2024',2021,2024),('2025-2026',2025,2026)]


def select(frame,scores):
    chosen=frame.assign(score=np.asarray(scores)).sort_values(['trade_date','score','ts_code'],ascending=[True,False,True])
    chosen=chosen.groupby('trade_date',sort=False).head(3)
    known=chosen.loc[chosen.label_status.eq('closed')&chosen.economic_target.notna()].copy()
    known['win']=known.economic_target.gt(0)
    daily=known.groupby('trade_date',as_index=True).agg(win=('win','mean'),mean=('economic_target','mean'),known=('win','size'))
    daily.index=pd.DatetimeIndex(daily.index)
    return chosen,known,daily


def run():
    OUTPUT.mkdir(exist_ok=True,parents=True)
    frozen=json.loads((SOURCE/'manifest.json').read_text(encoding='utf-8'))
    for name,digest in frozen['output_hashes'].items():
        if r._sha256(SOURCE/name)!=digest:raise ValueError('D33 source drift: '+name)
    d42=json.loads((D42/'manifest.json').read_text(encoding='utf-8'))
    if r._sha256(D42/'paths.parquet')!=d42['output_hashes']['paths.parquet']:raise ValueError('D42 paths drift')
    candidates=pd.read_parquet(SOURCE/'labels.parquet')
    paths=pd.read_parquet(D42/'paths.parquet');events=paths.loc[paths.scenario.eq('risk7_h20')].copy()
    features=history_features(candidates,events)
    mapping=events.loc[events.status.eq('complete')].set_index('episode_id').economic_return_pct/100
    features['economic_target']=features.episode_id.map(mapping).where(features.label_status.eq('closed'))
    features.to_parquet(OUTPUT/'panel.parquet',index=False)
    scores=reliability_scores(features);scores.to_parquet(OUTPUT/'scores.parquet',index=False)
    calendar=pd.DatetimeIndex(pd.read_csv(SOURCE/'equity.csv').trade_date.iloc[1:])
    chosen,known,baseline=select(features,features.rank_score)
    rows=[];intervals=[];gate_inputs={};daily_rows=[]
    for name in ['top3_baseline',*scores]:
        selected,actual,daily=select(features,features.rank_score if name=='top3_baseline' else scores[name])
        daily_rows.append(daily.reset_index().assign(candidate_id=name))
        for period,lo,hi in PERIODS:
            mask=pd.to_datetime(selected.trade_date).dt.year.between(lo,hi)
            obs=actual.loc[pd.to_datetime(actual.trade_date).dt.year.between(lo,hi)]
            days=daily.loc[daily.index.year.to_series(index=daily.index).between(lo,hi)]
            rows.append(dict(candidate_id=name,period=period,selected=int(mask.sum()),observed=len(obs),
                coverage=len(obs)/int(mask.sum()),win_rate=obs.economic_target.gt(0).mean(),
                mean_return=obs.economic_target.mean(),daily_win=days.win.mean(),daily_mean=days['mean'].mean(),
                stock_history_n_median=selected.loc[mask,'stock_n'].median()))
            if name=='top3_baseline':continue
            common=daily.index.intersection(baseline.index)
            common=common[(common.year>=lo)&(common.year<=hi)]
            cal=calendar[(calendar.year>=lo)&(calendar.year<=hi)]
            gate_inputs[(name,period)]=dict(dates=len(common),win_delta=float((daily.loc[common,'win']-baseline.loc[common,'win']).mean()),
                mean_delta=float((daily.loc[common,'mean']-baseline.loc[common,'mean']).mean()))
            for metric in ['win','mean']:
                delta=daily.loc[common,metric]-baseline.loc[common,metric]
                intervals.append(dict(candidate_id=name,period=period,metric=metric,
                    **r.calendar_bootstrap(delta,cal,block_length=60,samples=1000,seed=7)))
    for item,p in zip(intervals,r.holm_adjust([x['p_centered'] for x in intervals])):item['holm_p']=p
    summary=pd.DataFrame(rows);summary.to_csv(OUTPUT/'screen.csv',index=False)
    pd.DataFrame(intervals).to_csv(OUTPUT/'intervals.csv',index=False)
    pd.concat(daily_rows,ignore_index=True).to_csv(OUTPUT/'daily_screen.csv',index=False)
    gates={}
    for name in scores:
        checks={}
        for period in ['2021-2024','2025-2026']:
            v=gate_inputs[(name,period)]
            checks[period+'_win_positive']=v['win_delta']>0
            checks[period+'_mean_positive']=v['mean_delta']>0
            checks[period+'_at_least30_dates']=v['dates']>=30
            actual=summary.loc[summary.candidate_id.eq(name)&summary.period.eq(period)].iloc[0]
            base=summary.loc[summary.candidate_id.eq('top3_baseline')&summary.period.eq(period)].iloc[0]
            checks[period+'_coverage']=actual.observed>=.9*base.observed
        gates[name]=dict(authorized_account=bool(all(checks.values())),checks=checks,
            formal_upgrade=False,scope='conditional nonrandom observed labels, not portfolio performance')
    r._write_json(OUTPUT/'screen_gates.json',gates)
    r._write_json(OUTPUT/'paired_deltas.json',{name:{period:gate_inputs[(name,period)] for period,_,_ in PERIODS} for name in scores})
    r._write_json(OUTPUT/'coverage_audit.json',dict(candidates=len(features),mature_events=int(events.status.eq('complete').sum()),
        candidates_no_stock_history=int(features.stock_n.eq(0).sum()),
        by_year=features.groupby(pd.to_datetime(features.trade_date).dt.year).stock_n.agg(['count','median','max']).to_dict('index'),
        prior_strength=20,strict_maturity_before_signal=True,blocked_not_relabelled=True))
    r._write_json(OUTPUT/'registry.json',dict(spec_sha256=r._sha256(OUTPUT/'SPEC.md'),candidates=list(scores),
        code_hashes={n:r._sha256(Path(__file__).with_name(n)) for n in ['signal_reliability.py','strategy_one_d45.py']},
        source_hashes={str(p):r._sha256(p) for p in [SOURCE/'manifest.json',SOURCE/'labels.parquet',D42/'paths.parquet']},
        authorized_accounts=[n for n,g in gates.items() if g['authorized_account']],formal_strategy='unchanged D23'))
    print('[D45] screen gates',gates,flush=True)


if __name__=='__main__':run()
