"""Review D32 artifacts without rerunning indicators or changing execution."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd

from core.quant.config import QuantSettings
from core.quant.data.repository import QuantRepository
from core.quant.research.calendar_statistics import calendar_bootstrap, holm_adjust
from core.quant.research.broad_audit import original_order_id
from core.quant.research.strategy_one_d31 import _write_json
from core.quant.research.strategy_one_unlimited import _sha256


def controlled_frontier(summary):
    rows=[]
    for family in ('rank','position','exit'):
        ids=summary.candidate_id
        mask=(ids.str.startswith(('wf_','single_'))|ids.eq('top3_baseline') if family=='rank'
              else ids.str.startswith('position_') if family=='position'
              else ids.str.startswith(('exit_','overlay_')))
        group=summary.loc[mask|ids.eq('d23_baseline')]
        for _,row in group.iterrows():
            dominated=((group.annualized_return>=row.annualized_return)&(group.max_drawdown<=row.max_drawdown)&
                ((group.annualized_return>row.annualized_return)|(group.max_drawdown<row.max_drawdown))).any()
            rows.append(dict(family=family,candidate_id=row.candidate_id,pareto=not bool(dominated)))
    return pd.DataFrame(rows)


def paired_log_returns(candidate,baseline):
    def returns(frame):
        values=frame.set_index(pd.DatetimeIndex(frame.trade_date)).equity
        if values.index.has_duplicates or not values.index.is_monotonic_increasing or values.le(0).any():
            raise ValueError('invalid equity calendar or value')
        return np.log(values/values.shift(1)).iloc[1:]
    a,b=returns(candidate),returns(baseline)
    if not a.index.equals(b.index): raise ValueError('equity calendar mismatch')
    return a-b


def execution_check(folder,expected_closed):
    audit=json.loads((folder/'audit.json').read_text(encoding='utf-8'))
    curve=pd.read_csv(folder/'equity.csv')
    fills=pd.read_csv(folder/'fills.csv')
    orders=pd.read_csv(folder/'orders.csv')
    joined=fills.assign(order_id=fills.order_id.map(original_order_id)).merge(
        orders[['order_id','signal_date','price_field']],on='order_id',validate='many_to_one')
    trades=pd.read_csv(folder/'trades.csv')
    return bool(len(joined)==len(fills) and audit['next_open'] and audit['buy_lots'] and audit['min_cash']>=-.01
        and pd.to_datetime(joined.trade_date).gt(pd.to_datetime(joined.signal_date)).all()
        and joined.price_field.eq('open').all() and curve.cash.ge(-.01).all()
        and len(trades)==int(expected_closed))


def daily_selection(frame, scores):
    chosen=frame.assign(score=scores.to_numpy()).sort_values(
        ['trade_date','score','ts_code'],ascending=[True,False,True])
    chosen=chosen.loc[chosen.entry_hit].groupby('trade_date').head(3)
    observed=chosen.loc[chosen.label.notna() & chosen.entered].copy()
    observed['win']=observed.label.gt(0)
    result=observed.groupby('trade_date').agg(win=('win','mean'),mean=('label','mean'))
    result.index=pd.DatetimeIndex(result.index)
    return result


def review(output):
    panel=pd.read_parquet(output/'candidate_panel.parquet')
    predictions=pd.read_parquet(output/'learned_scores.parquet')
    if len(predictions)!=len(panel): raise ValueError('score/panel alignment')
    manifest=json.loads((output/'manifest.json').read_text(encoding='utf-8'))
    repository=QuantRepository(QuantSettings.from_env().db_path,read_only=True)
    try:
        calendar=pd.DatetimeIndex(repository.load_trade_dates(
            pd.Timestamp(manifest['period']['start']).date(),
            pd.Timestamp(manifest['period']['end']).date()))
    finally: repository.close()
    periods={'2021-2024':(2021,2024),'2025-2026':(2025,2026),'2021+':(2021,2026)}
    baseline=daily_selection(panel,panel.rank_score)
    intervals=[]
    for name in predictions:
        candidate=daily_selection(panel,predictions[name])
        for period,(lo,hi) in periods.items():
            cal=calendar[(calendar.year>=lo)&(calendar.year<=hi)]
            for metric in ('win','mean'):
                delta=(candidate[metric]-baseline[metric]).dropna()
                delta=delta.loc[(delta.index.year>=lo)&(delta.index.year<=hi)]
                intervals.append(dict(candidate_id=name,period=period,metric=metric,
                    **calendar_bootstrap(delta,cal,samples=1000,block_length=20)))
    adjusted=holm_adjust([r['p_centered'] for r in intervals])
    for row,p in zip(intervals,adjusted): row['holm_p']=p
    pd.DataFrame(intervals).to_csv(output/'learned_rank_intervals.csv',index=False)

    summary=pd.read_csv(output/'comparison.csv')
    base=pd.read_csv(output/'d23_baseline'/'trades.csv')
    matched=[]; cases=[]; reason_rows=[]
    for cid in summary.candidate_id:
        if not cid.startswith('exit_'): continue
        trades=pd.read_csv(output/cid/'trades.csv')
        paired=trades.merge(base,on=['ts_code','entry_date'],suffixes=('_candidate','_baseline'),validate='one_to_one')
        paired['delta_pct']=paired.return_pct_candidate-paired.return_pct_baseline
        matched.append(dict(candidate_id=cid,pairs=len(paired),baseline_events=len(base),
             better_fraction=float(paired.delta_pct.gt(0).mean()),mean_delta_pct=float(paired.delta_pct.mean()),
             median_delta_pct=float(paired.delta_pct.median()),
             mean_holding_candidate=float(paired.holding_days_candidate.mean()),
             mean_holding_baseline=float(paired.holding_days_baseline.mean())))
        for side,subset in [('helped',paired.nlargest(3,'delta_pct')),('hurt',paired.nsmallest(3,'delta_pct'))]:
            for _,row in subset.iterrows():
                cases.append(dict(candidate_id=cid,side=side,ts_code=row.ts_code,entry_date=row.entry_date,
                     baseline_exit=row.exit_date_baseline,candidate_exit=row.exit_date_candidate,
                     baseline_return_pct=row.return_pct_baseline,candidate_return_pct=row.return_pct_candidate,
                     delta_pct=row.delta_pct,candidate_reason=row.exit_reason_candidate))
        audit=json.loads((output/cid/'audit.json').read_text(encoding='utf-8'))
        reasons=audit['exit_reasons']; total=sum(reasons.values())
        for reason,count in reasons.items():
            reason_rows.append(dict(candidate_id=cid,reason=reason,count=count,fraction=count/total))
    pd.DataFrame(matched).to_csv(output/'matched_exit_diagnostics.csv',index=False)
    pd.DataFrame(cases).to_csv(output/'exit_cases.csv',index=False)
    pd.DataFrame(reason_rows).to_csv(output/'exit_reason_shares.csv',index=False)

    checks={}
    for cid in summary.candidate_id:
        checks[cid]=execution_check(output/cid,summary.set_index('candidate_id').loc[cid,'closed_event_count'])
    identity=summary.set_index('candidate_id')
    fields=['annualized_return','max_drawdown','sharpe','event_win_rate','average_event_return']
    fixed10={f:abs(identity.loc['position_fixed10',f]-identity.loc['d23_baseline',f])<1e-8 for f in fields}
    a=pd.read_csv(output/'d23_baseline'/'equity.csv')
    b=pd.read_csv(output/'position_fixed10'/'equity.csv')
    fixed10['full_equity_equal']=a.equals(b)
    code_parity={name:_sha256(Path(__file__).with_name(name))==digest for name,digest in manifest['code_hashes'].items()}
    artifact_parity={name:_sha256(output/name)==digest for name,digest in manifest['output_hashes'].items()}
    learning=json.loads((output/'learning_audit.json').read_text(encoding='utf-8'))
    training_past=all(pd.Timestamp(row['max_label_date'])<pd.Timestamp(f"{row['test_year']}-01-01") for row in learning)
    payload=dict(execution_checks=checks,fixed10_control=fixed10,code_parity=code_parity,
        original_artifact_parity=artifact_parity,training_labels_past=training_past,
        candidate_count=len(panel),feature_count=len([c for c in panel if c.startswith('f_')]),
        review_code_sha256=_sha256(Path(__file__)),
        note='Exit same-entry pairs are descriptive; entry-set changes and censoring prevent causal interpretation.')
    _write_json(output/'independent_review.json',payload)
    if not all(checks.values()) or not all(fixed10.values()) or not all(code_parity.values()) or not all(artifact_parity.values()) or not training_past:
        raise ValueError('D32 independent review failed')
    return dict(verified=len(checks),status='passed')


def review_followup(output):
    followup=output/'rank-followup'
    manifest=json.loads((followup/'manifest.json').read_text(encoding='utf-8'))
    if manifest['status']!='complete': raise ValueError('followup incomplete')
    hashes={name:_sha256(followup/name)==digest for name,digest in manifest['output_hashes'].items()}
    inputs={name:_sha256(output/name)==digest for name,digest in manifest['inputs'].items()}
    code=dict(followup=_sha256(Path(__file__).with_name('broad_followup.py'))==manifest['code_sha256'],
              audit=_sha256(Path(__file__).with_name('broad_audit.py'))==manifest['audit_code_sha256'])
    summary=pd.concat([pd.read_csv(output/'comparison.csv'),pd.read_csv(followup/'comparison.csv')],ignore_index=True)
    if summary.candidate_id.duplicated().any(): raise ValueError('duplicate replay ID')
    new=summary.tail(manifest['trial_count'])
    checks={r.candidate_id:execution_check(followup/r.candidate_id,r.closed_event_count) for r in new.itertuples()}
    if not all(hashes.values()) or not all(inputs.values()) or not all(code.values()) or not all(checks.values()):
        raise ValueError('followup verification failed')
    controlled_frontier(summary).to_csv(output/'controlled_frontiers.csv',index=False)
    summary.to_csv(output/'all_comparison.csv',index=False)
    curves={r.candidate_id:pd.read_csv((followup if r.candidate_id in checks else output)/r.candidate_id/'equity.csv')
            for r in summary.itertuples()}
    intervals=[]; annual=[]
    for cid,curve in curves.items():
        values=curve.set_index(pd.DatetimeIndex(curve.trade_date)).equity
        changes=values.pct_change().iloc[1:]
        for year,group in changes.groupby(changes.index.year):
            annual.append(dict(candidate_id=cid,year=year,return_fraction=float((1+group).prod()-1),observations=len(group)))
        if cid in ('d23_baseline','top3_baseline'): continue
        control='top3_baseline' if cid.startswith(('wf_','single_')) else 'd23_baseline'
        delta=paired_log_returns(curve,curves[control])
        for period,lo,hi in [('full',2016,2026),('2016-2020',2016,2020),('2021-2024',2021,2024),('2025-2026',2025,2026)]:
            part=delta.loc[(delta.index.year>=lo)&(delta.index.year<=hi)]
            intervals.append(dict(candidate_id=cid,comparator=control,period=period,
                **calendar_bootstrap(part,part.index,samples=1000,block_length=20)))
    for row,p in zip(intervals,holm_adjust([r['p_centered'] for r in intervals])): row['holm_p']=p
    pd.DataFrame(intervals).to_csv(output/'portfolio_delta_intervals.csv',index=False)
    pd.DataFrame(annual).to_csv(output/'annual_portfolio_returns.csv',index=False)
    base=pd.read_csv(output/'d23_baseline'/'trades.csv');cases=[];matches=[]
    for cid in new.candidate_id:
        if not cid.startswith('overlay_'):continue
        trades=pd.read_csv(followup/cid/'trades.csv')
        pairs=trades.merge(base,on=['ts_code','entry_date'],suffixes=('_candidate','_baseline'),validate='one_to_one')
        pairs['delta_pct']=pairs.return_pct_candidate-pairs.return_pct_baseline
        matches.append(dict(candidate_id=cid,pairs=len(pairs),better_fraction=float(pairs.delta_pct.gt(0).mean()),
                            mean_delta_pct=float(pairs.delta_pct.mean())))
        for side,subset in [('helped',pairs.nlargest(3,'delta_pct')),('hurt',pairs.nsmallest(3,'delta_pct'))]:
            for _,r in subset.iterrows():
                cases.append(dict(candidate_id=cid,side=side,ts_code=r.ts_code,entry_date=r.entry_date,
                    baseline_exit=r.exit_date_baseline,candidate_exit=r.exit_date_candidate,
                    baseline_return_pct=r.return_pct_baseline,candidate_return_pct=r.return_pct_candidate,
                    delta_pct=r.delta_pct,candidate_reason=r.exit_reason_candidate))
    pd.DataFrame(matches).to_csv(output/'overlay_matched.csv',index=False)
    pd.DataFrame(cases).to_csv(output/'overlay_cases.csv',index=False)
    yearly=pd.DataFrame(annual).pivot(index='year',columns='candidate_id',values='return_fraction')
    challenger='overlay_macd_div_profit'
    log_gain=np.log1p(yearly[challenger])-np.log1p(yearly.d23_baseline)
    trades=pd.read_csv(followup/challenger/'trades.csv')
    triggered=trades.loc[trades.exit_reason.eq('broad_macd_div')]
    _write_json(output/'challenger_concentration.json',dict(candidate_id=challenger,
        trigger_count=len(triggered),closed_episodes=len(trades),
        trigger_trades=triggered.to_dict('records'),year_log_relative_gain=log_gain.to_dict(),
        year2024_share_of_total_log_relative_gain=float(log_gain.loc[2024]/log_gain.sum()),
        annual_geometric_relative_gain_excluding2024=float(np.expm1(log_gain.drop(2024).mean())),
        limitation='Year-return decomposition only; excluding a year is not a rerun counterfactual.'))
    _write_json(output/'followup_review.json',dict(status='passed',execution_checks=checks,
        output_hashes=hashes,input_hashes=inputs,code_parity=code,total_replays=len(summary),
        bootstrap_tests=len(intervals),review_code_sha256=_sha256(Path(__file__)),
        statistic='Mean daily paired log-return difference; not absolute CAGR difference.',
        limitation='All history already observed; retrospective multiplicity adjustment does not remove research selection bias.'))
    return dict(status='passed',followup_verified=len(checks),total_replays=len(summary))


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,default=Path('research/backtests/2026-10-09-d32-broad-mining'))
    args=parser.parse_args()
    print(review(args.output))
    if (args.output/'rank-followup'/'manifest.json').exists():print(review_followup(args.output))
