"""Independent D41 saved-ledger, label, learning and intervention review."""
from pathlib import Path
from datetime import date
import json
import numpy as np
import pandas as pd
from core.quant.contracts import Fill,OrderSide
from core.quant.engine.corporate_actions import CorporateActionEvent
from core.quant.research import strategy_one_d33_rank as r
from core.quant.research.conditional_continuation import FEATURES,training_sample,annual_models,predict_pair
from core.quant.research.holding_state_exit import episode_weights


def quality_metrics(target,mean,risk,weights,prior):
    y=(target<-.03).astype(float)
    return dict(mean_absolute_error=float(np.average(np.abs(target-mean),weights=weights)),
        risk_brier=float(np.average((y-risk)**2,weights=weights)),
        prior_brier=float(np.average((y-prior)**2,weights=weights)),
        observed_extra_loss_rate=float(np.average(y,weights=weights)))


def validate_targets(panel,paths):
    source=paths.set_index(['episode_id','scenario'])
    final=paths.groupby('episode_id').maturity_date.max()
    for row in panel.itertuples():
        target=source.loc[(row.episode_id,'risk7_h40')]
        immediate=source.loc[(row.episode_id,f'pure_h{int(row.age)}')]
        if target.status!='complete' or immediate.status!='complete':raise ValueError('incomplete target')
        if target.age_at_request<row.age or (target.age_at_request==row.age and target.exit_reason!='max_holding'):
            raise ValueError('already exited state')
        if abs(row.target-(target.economic_return_pct-immediate.economic_return_pct)/100)>1e-10:
            raise ValueError('cashflow target mismatch')
        if row.maturity_date!=final.loc[row.episode_id]:raise ValueError('whole episode maturity mismatch')
    return len(panel)


def load_fills(folder):
    result=[]
    for row in pd.read_csv(folder/'fills.csv').to_dict('records'):
        row['side']=OrderSide(row['side']);row['trade_date']=date.fromisoformat(row['trade_date'])
        result.append(Fill(**row))
    return result


def load_actions(folder):
    result=[]
    for row in pd.read_csv(folder/'corporate_actions.csv').to_dict('records'):
        result.append(CorporateActionEvent(ts_code=row['ts_code'],effective_date=date.fromisoformat(row['effective_date']),
            cash_amount=float(row['cash_amount']),stock_shares=int(row['stock_shares'])))
    return result


def review(output):
    output=Path(output)
    manifest=json.loads((output/'manifest.json').read_text(encoding='utf-8'))
    for name,digest in manifest['output_hashes'].items():
        if name in {'independent_review.json','matched_diagnostics.csv','cases.csv','model_quality.csv'}:continue
        if r._sha256(output/name)!=digest:raise ValueError('artifact drift: '+name)
    for name,digest in manifest['input_hashes'].items():
        if r._sha256(Path(name))!=digest:raise ValueError('source drift: '+name)
    for name,digest in manifest['code_hashes'].items():
        if r._sha256(Path(__file__).with_name(name))!=digest:raise ValueError('code drift: '+name)
    panel=pd.read_parquet(output/'continuation_panel.parquet')
    paths=pd.read_csv(Path('research/backtests/2026-10-10-d40-executable-exit-paths/paths.csv'))
    checked=validate_targets(panel,paths)
    models,learning=annual_models(panel)
    saved=json.loads((output/'learning_audit.json').read_text(encoding='utf-8'))
    if json.dumps(learning,sort_keys=True)!=json.dumps(saved,sort_keys=True):raise ValueError('saved annual fit mismatch')
    for row in saved:
        train=training_sample(panel,date(row['year'],1,1))
        if pd.to_datetime(train.maturity_date).max()>=pd.Timestamp(f"{row['year']}-01-01"):
            raise ValueError('future training label')
    quality=[]
    for row in saved:
        year=row['year']
        train=training_sample(panel,date(year,1,1))
        tw=episode_weights(train).to_numpy(float)
        prior=float(np.average(train.target.lt(-.03),weights=tw))
        test=panel.loc[pd.to_datetime(panel.trade_date).dt.year.eq(year)].dropna(subset=FEATURES)
        if test.empty:continue
        for family in ['ridge','tree']:
            mean,risk=predict_pair(models[year][family],test[FEATURES].to_numpy(float))
            quality.append(dict(year=year,family=family,rows=len(test),episodes=test.episode_id.nunique(),
                **quality_metrics(test.target.to_numpy(float),mean,risk,episode_weights(test).to_numpy(float),prior)))
    pd.DataFrame(quality).to_csv(output/'model_quality.csv',index=False)
    summary=pd.read_csv(output/'comparison.csv').set_index('candidate_id')
    base=pd.read_csv(output/'top3_baseline/trades.csv')
    base_early=pd.read_csv(output/'top3_baseline/equity.csv')
    base_early=base_early.loc[pd.to_datetime(base_early.trade_date).dt.year<2021]
    ledger_checks={};diagnostics=[];cases=[]
    for name,row in summary.iterrows():
        folder=output/name
        if not r.execution_check(folder,row.closed_event_count):raise ValueError('saved execution audit failed')
        reconstructed=pd.DataFrame(r.closed_episode_rows(load_fills(folder),load_actions(folder)))
        saved_trades=pd.read_csv(folder/'trades.csv')
        match=reconstructed.merge(saved_trades,on=['ts_code','entry_date','exit_date'],validate='one_to_one',suffixes=('_re','_saved'))
        if len(match)!=len(saved_trades):raise ValueError('closed episode mismatch')
        for col in ['quantity_bought','quantity_sold','gross_pnl','net_pnl','return_pct']:
            if not np.allclose(match[col+'_re'],match[col+'_saved'],rtol=0,atol=1e-7):
                raise ValueError('saved dividend/fees episode mismatch: '+col)
        ledger_checks[name]=len(match)
        if name=='top3_baseline':continue
        curve=pd.read_csv(folder/'equity.csv');early=curve.loc[pd.to_datetime(curve.trade_date).dt.year<2021]
        pd.testing.assert_frame_equal(base_early,early)
        same=saved_trades.merge(base,on=['ts_code','entry_date'],validate='one_to_one',suffixes=('_candidate','_base'))
        same['delta']=same.return_pct_candidate-same.return_pct_base
        requests=pd.read_csv(folder/'model_requests.csv')
        samples=pd.read_csv(folder/'state_samples.csv')
        diagnostics.append(dict(candidate_id=name,matched_closed=len(same),
            candidate_closed=len(saved_trades),baseline_closed=len(base),
            matched_mean_delta_pct=same.delta.mean(),early_requests=int(requests.age.lt(20).sum()),
            twenty_day_rejections=int(requests.age.eq(20).sum()),
            extension_approvals=int((samples.age.eq(20)&samples.decision.isna()).sum()),
            actual_early_closed=int(saved_trades.exit_reason.eq('continuation_early').sum())))
        for side,part in [('helped',same.nlargest(3,'delta')),('hurt',same.nsmallest(3,'delta'))]:
            for case in part.itertuples():
                cases.append(dict(candidate_id=name,side=side,ts_code=case.ts_code,entry_date=case.entry_date,
                    candidate_return_pct=case.return_pct_candidate,baseline_return_pct=case.return_pct_base,
                    delta_pct=case.delta,exit_reason=case.exit_reason_candidate))
    pd.DataFrame(diagnostics).to_csv(output/'matched_diagnostics.csv',index=False)
    pd.DataFrame(cases).to_csv(output/'cases.csv',index=False)
    intervals=pd.read_csv(output/'intervals.csv')
    if len(intervals)!=12:raise ValueError('missing preregistered tests')
    audit=dict(status='passed',source_targets_checked=checked,whole_episode_training=True,
        annual_fits_reproduced=True,saved_ledger_closed_checks=ledger_checks,
        learning_curves_equal=True,tests=len(intervals),
        positive_holm_significant=int(((intervals.estimate>0)&(intervals.holm_p<.05)).sum()),
        review_code_sha256=r._sha256(Path(__file__)))
    r._write_json(output/'independent_review.json',audit)
    return audit


if __name__=='__main__':
    print(review('research/backtests/2026-10-11-d41-conditional-continuation'))
