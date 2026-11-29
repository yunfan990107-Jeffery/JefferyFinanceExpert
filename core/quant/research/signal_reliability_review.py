"""D45 independent strict-asof SQL history and conditional-screen review."""
from pathlib import Path
import json
import duckdb
import numpy as np
import pandas as pd
from core.quant.research import strategy_one_d33_rank as r
from core.quant.research.strategy_one_d45 import OUTPUT,SOURCE,D42,PERIODS,select
from core.quant.research.signal_reliability import reliability_scores


def review():
    registry=json.loads((OUTPUT/'registry.json').read_text(encoding='utf-8'))
    if r._sha256(OUTPUT/'SPEC.md')!=registry['spec_sha256']:raise ValueError('D45 spec drift')
    for name,digest in registry['code_hashes'].items():
        if r._sha256(Path(__file__).with_name(name))!=digest:raise ValueError('D45 code drift')
    for name,digest in registry['source_hashes'].items():
        if r._sha256(Path(name))!=digest:raise ValueError('D45 source drift')
    panel=pd.read_parquet(OUTPUT/'panel.parquet')
    paths=pd.read_parquet(D42/'paths.parquet')
    events=paths.loc[paths.scenario.eq('risk7_h20')&paths.status.eq('complete')].copy()
    candidates=panel[['ts_code','trade_date']].reset_index().rename(columns={'index':'row_id'})
    events['maturity_date']=pd.to_datetime(events.maturity_date)
    con=duckdb.connect()
    try:
        con.register('candidates',candidates);con.register('events',events)
        sql='''WITH stock_days AS (
            SELECT ts_code,maturity_date d,count(*) n,sum(CASE WHEN economic_return_pct>0 THEN 1 ELSE 0 END) w,
                sum(economic_return_pct/100) r FROM events GROUP BY ts_code,maturity_date),
            stock AS (SELECT ts_code,d,sum(n) OVER z n,sum(w) OVER z w,sum(r) OVER z r
                FROM stock_days WINDOW z AS (PARTITION BY ts_code ORDER BY d ROWS UNBOUNDED PRECEDING)),
            pool_days AS (SELECT maturity_date d,count(*) n,
                sum(CASE WHEN economic_return_pct>0 THEN 1 ELSE 0 END) w,sum(economic_return_pct/100) r
                FROM events GROUP BY maturity_date),
            pool AS (SELECT d,sum(n) OVER z n,sum(w) OVER z w,sum(r) OVER z r
                FROM pool_days WINDOW z AS (ORDER BY d ROWS UNBOUNDED PRECEDING))
            SELECT c.row_id,coalesce(s.n,0) stock_n,coalesce(g.n,0) pool_n,
                (coalesce(s.w,0)+20*CASE WHEN g.n>0 THEN g.w/g.n ELSE .5 END)/(coalesce(s.n,0)+20) history_win,
                (coalesce(s.r,0)+20*CASE WHEN g.n>0 THEN g.r/g.n ELSE 0 END)/(coalesce(s.n,0)+20) history_mean
            FROM candidates c ASOF LEFT JOIN stock s ON c.ts_code=s.ts_code AND c.trade_date>s.d
            ASOF LEFT JOIN pool g ON c.trade_date>g.d ORDER BY c.row_id'''
        independent=con.execute(sql).df()
    finally:con.close()
    for column in ['stock_n','pool_n','history_win','history_mean']:
        if not np.allclose(panel[column],independent[column],rtol=0,atol=1e-12):raise ValueError('strict-asof history mismatch: '+column)
    mapping=events.set_index('episode_id').economic_return_pct/100
    expected=panel.episode_id.map(mapping).where(panel.label_status.eq('closed'))
    if not np.allclose(panel.economic_target,expected,rtol=0,atol=1e-12,equal_nan=True):raise ValueError('conditional target mismatch')
    if panel.loc[panel.label_status.eq('blocked_by_position'),'economic_target'].notna().any():raise ValueError('fabricated blocked label')
    scores=reliability_scores(panel)
    pd.testing.assert_frame_equal(scores,pd.read_parquet(OUTPUT/'scores.parquet'),check_exact=True)
    _,_,baseline=select(panel,panel.rank_score)
    saved=pd.read_csv(OUTPUT/'screen.csv').set_index(['candidate_id','period'])
    all_daily=[];intervals=[];gates={}
    calendar=pd.DatetimeIndex(pd.read_csv(SOURCE/'equity.csv').trade_date.iloc[1:])
    for name in ['top3_baseline',*scores]:
        selected,actual,daily=select(panel,panel.rank_score if name=='top3_baseline' else scores[name])
        all_daily.append(daily.reset_index().assign(candidate_id=name))
        checks={}
        for period,lo,hi in PERIODS:
            mask=pd.to_datetime(selected.trade_date).dt.year.between(lo,hi)
            known=actual.loc[pd.to_datetime(actual.trade_date).dt.year.between(lo,hi)]
            dates=daily.loc[daily.index.year.to_series(index=daily.index).between(lo,hi)]
            expected=dict(selected=int(mask.sum()),observed=len(known),coverage=len(known)/int(mask.sum()),
                win_rate=known.economic_target.gt(0).mean(),mean_return=known.economic_target.mean(),
                daily_win=dates.win.mean(),daily_mean=dates['mean'].mean(),stock_history_n_median=selected.loc[mask,'stock_n'].median())
            for field,value in expected.items():
                if abs(saved.loc[(name,period),field]-value)>1e-12:raise ValueError('screen statistic mismatch')
            if name=='top3_baseline':continue
            common=daily.index.intersection(baseline.index);common=common[(common.year>=lo)&(common.year<=hi)]
            cal=calendar[(calendar.year>=lo)&(calendar.year<=hi)]
            if period!='full':
                checks[period+'_win_positive']=(daily.loc[common,'win']-baseline.loc[common,'win']).mean()>0
                checks[period+'_mean_positive']=(daily.loc[common,'mean']-baseline.loc[common,'mean']).mean()>0
                checks[period+'_at_least30_dates']=len(common)>=30
                checks[period+'_coverage']=len(known)>=.9*saved.loc[('top3_baseline',period),'observed']
            for metric in ['win','mean']:
                delta=daily.loc[common,metric]-baseline.loc[common,metric]
                intervals.append(dict(candidate_id=name,period=period,metric=metric,
                    **r.calendar_bootstrap(delta,cal,block_length=60,samples=1000,seed=7)))
        if name!='top3_baseline':gates[name]=bool(all(checks.values()))
    for item,p in zip(intervals,r.holm_adjust([x['p_centered'] for x in intervals])):item['holm_p']=p
    pd.testing.assert_frame_equal(pd.DataFrame(intervals),pd.read_csv(OUTPUT/'intervals.csv'),check_dtype=False,rtol=1e-10,atol=1e-12)
    actual_gates=json.loads((OUTPUT/'screen_gates.json').read_text(encoding='utf-8'))
    if gates!={name:bool(g['authorized_account']) for name,g in actual_gates.items()}:raise ValueError('gate mismatch')
    result=dict(status='passed',independent_sql_history_rows=len(panel),mature_economic_events=len(events),
        strict_asof=True,scores_checked=len(scores)*len(scores.columns),paired_tests=len(intervals),
        authorized_accounts=[n for n,g in gates.items() if g],no_fabricated_held_labels=True,
        formal_strategy='unchanged D23',review_code_sha256=r._sha256(Path(__file__)))
    r._write_json(OUTPUT/'independent_review.json',result)
    return result


if __name__=='__main__':print(review())
