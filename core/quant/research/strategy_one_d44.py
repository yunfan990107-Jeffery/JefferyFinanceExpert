"""D44 six-account startup risk study plus two fixed slippage stress controls."""
from pathlib import Path
from dataclasses import asdict,replace
from datetime import date
import argparse
import hashlib
import json
import time
import numpy as np
import pandas as pd
from core.quant.research import strategy_one_d33_rank as r
from core.quant.research.strategy_one_d43 import OUTPUT as D43,D42,verify_source
from core.quant.research.startup_policy_labels import build_labels,annual_models
from core.quant.research.startup_risk_policy import StartupRiskPolicy,RiskPolicyEngine
from core.quant.research.startup_attribution import JOINT
from core.quant.data.repository import QuantRepository

OUTPUT=Path('research/backtests/2026-10-17-d44-startup-risk-policy')
PERIODS=[('full',2016,2026),('2021-2024',2021,2024),('2025-2026',2025,2026)]
ACCOUNT_MODES=[(scope,mode) for scope in ['d23','top3'] for mode in ['baseline','risk25','placebo25']]
CODE=['startup_policy_labels.py','startup_risk_policy.py','strategy_one_d44.py']


def prepare_models():
    verify_source()
    frozen=json.loads((D43/'manifest.json').read_text(encoding='utf-8'))
    for name,digest in frozen['output_hashes'].items():
        if r._sha256(D43/name)!=digest:raise ValueError('D43 artifact drift: '+name)
    for name,digest in frozen['code_hashes'].items():
        if r._sha256(Path(name))!=digest:raise ValueError('D43 code drift: '+name)
    old=pd.read_parquet(D43/'panel.parquet');paths=pd.read_parquet(D42/'paths.parquet')
    panel=build_labels(old,paths)
    panel.to_parquet(OUTPUT/'panel.parquet',index=False)
    models,learning,predictions,quality=annual_models(panel)
    r._write_json(OUTPUT/'learning_audit.json',learning)
    predictions.to_parquet(OUTPUT/'predictions.parquet',index=False)
    quality.to_csv(OUTPUT/'model_quality.csv',index=False)
    r._write_json(OUTPUT/'panel_audit.json',dict(source_rows=len(old),rows=len(panel),episodes=panel.episode_id.nunique(),
        finite_rows=int(np.isfinite(panel[JOINT].to_numpy(float)).all(axis=1).sum()),
        target='risk7_h20 economic cashflow minus pure_h_age economic cashflow',features=JOINT))
    print('[D44] policy-aligned panel',len(panel),panel.episode_id.nunique(),'episodes',flush=True)
    return models


def prepare_execution():
    prepared=list(r._prepare(r.QuantSettings.from_env()))
    spec,bars,ranked,state,strong,actions,benchmark,calendar,metadata=prepared
    repo=QuantRepository(r.QuantSettings.from_env().db_path,read_only=True)
    try:
        market=repo.load_market_states(date(2015,1,1),calendar[-1],'market.v1').sort_values('trade_date')
        data_window=repo.connection.execute('SELECT min(trade_date),max(trade_date) FROM raw_daily').fetchone()
        if repo.data_version()!=metadata['database_version']:raise ValueError('database changed during prepare')
    finally:repo.close()
    market=market.assign(market_breadth60=market.above_ma60_ratio,market_change5=market.above_ma60_ratio.diff(5))
    prepared[1]=bars.merge(market[['trade_date','market_breadth60','market_change5']],on='trade_date',how='left',validate='many_to_one')
    metadata['database_available_window']=[str(v) for v in data_window]
    return prepared


def verify_completed(folder,identity):
    marker=folder/'complete.json'
    if not marker.exists():return False
    saved=json.loads(marker.read_text(encoding='utf-8'))
    if saved['identity']!=identity:raise ValueError('completed account identity drift: '+str(folder))
    for name,digest in saved['hashes'].items():
        if r._sha256(folder/name)!=digest:raise ValueError('completed account artifact drift: '+name)
    return True


def run_account(scope,mode,prepared,models,identity,stress=False):
    name=f'{scope}_{mode}'+('_slip20' if stress else '')
    folder=OUTPUT/name;folder.mkdir(exist_ok=True)
    if verify_completed(folder,identity):
        print('[D44] verified cache',name,flush=True)
        return json.loads((folder/'metrics.json').read_text(encoding='utf-8'))
    spec,bars,ranked,_,strong,actions,benchmark,calendar,_=prepared
    selected=r.select_top3(ranked,ranked.rank_score.to_numpy()) if scope=='top3' else ranked
    frame=selected.loc[selected.entry_hit,['ts_code','trade_date','entry_hit','rank_score']].rename(
        columns={'entry_hit':r.HIT_COLUMN,'rank_score':r.SCORE_COLUMN})
    costs=r.CostModel.load_defaults()
    if stress:costs=replace(costs,slippage_rate=.002)
    rules=r._StrategyOneExitRules(spec,frame,bars,params=r.FIXED_EXIT_PARAMS)
    raw=r._SignalExecutor(spec,frame,rules,costs)
    capped=r.RecentCohortPositionCap(r.RegimePositionCap(raw,strong),rule='any_loss')
    overlay=StartupRiskPolicy(capped,bars,models,mode,lot_size=costs.lot_size)
    engine=RiskPolicyEngine(bars,1e6,costs,valuation_field='close',corporate_actions=actions,cancelled=overlay.cancelled)
    r._reset_order_counter();print('[D44] running',name,flush=True)
    result=engine.run(overlay)
    trades=r.add_signal_dates(r.closed_episode_rows(result.fills,result.corporate_actions),result.orders,result.fills)
    metrics=dict(candidate_id=name,scope=scope,policy=mode,stress=stress,
        **r.event_metrics(trades,signal_count=len(frame),buy_event_count=sum(f.side==r.OrderSide.BUY for f in result.fills)))
    metrics.update(r.compute_metrics(result.equity_curve,result.fills,decisions=result.decisions,
        benchmark=benchmark,corporate_actions=result.corporate_actions))
    metrics['trim_requests']=sum(x['quantity']>0 for x in overlay.requests)
    metrics['trim_filled_orders']=len({r.original_order_id(f.order_id) for f in result.fills if f.reason.startswith('startup_')})
    for period,(lo,hi) in r.SEGMENTS.items():
        metrics.update({period+'_'+k:v for k,v in r.portfolio_segment_metrics(result.equity_curve,lo,hi).items()})
    for filename,items in [('fills',result.fills),('orders',result.orders),('corporate_actions',result.corporate_actions)]:
        columns=None if items else ['ts_code','effective_date','cash_amount','stock_shares']
        pd.DataFrame([asdict(x) for x in items],columns=columns).to_csv(folder/(filename+'.csv'),index=False)
    pd.DataFrame(trades).to_csv(folder/'trades.csv',index=False)
    result.equity_curve.to_csv(folder/'equity.csv',index=False)
    pd.DataFrame(overlay.samples,columns=list(dict.fromkeys([
        'ts_code','entry_date','trade_date','risk_prediction','threshold','average_cost','raw_close',
        'shares','total_shares','pending_shares','already_handled',*JOINT]))).to_parquet(folder/'samples.parquet',index=False)
    pd.DataFrame(overlay.requests,columns=list(dict.fromkeys([
        'ts_code','entry_date','trade_date','risk_prediction','threshold','quantity','status','average_cost','raw_close',
        'shares','total_shares','pending_shares','already_handled',*JOINT]))).to_csv(folder/'requests.csv',index=False)
    pd.DataFrame(overlay.exposures).to_csv(folder/'exposures.csv',index=False)
    signal_dates={o.order_id:o.signal_date for o in result.orders}
    audit=dict(next_open=all(f.trade_date>signal_dates[r.original_order_id(f.order_id)] for f in result.fills),
        buy_lots=all(f.quantity%costs.lot_size==0 for f in result.fills if f.side==r.OrderSide.BUY),
        min_cash=float(result.equity_curve.cash.min()),rejections=result.reject_counts,cost_repairs=engine.cost_repairs,
        cancelled_orders=engine.cancelled_orders,source_model_years=list(models),costs=costs.to_dict())
    if not audit['next_open'] or audit['min_cash']<-.000001:raise ValueError('execution audit failed')
    r._write_json(folder/'audit.json',audit);r._write_json(folder/'metrics.json',metrics)
    if not r.execution_check(folder,metrics['closed_event_count']):raise ValueError('ledger review failed: '+name)
    if mode=='baseline' and not stress:
        reference=(Path('research/backtests/2026-10-09-d31-top3-add-exit/d23_baseline') if scope=='d23'
                   else Path('research/backtests/2026-10-10-d33-executable-labels/rank/top3_baseline'))
        saved=pd.read_csv(reference/'equity.csv')
        pd.testing.assert_frame_equal(result.equity_curve.astype({'trade_date':str}),saved,check_dtype=False,rtol=0,atol=1e-7)
        if audit['cost_repairs']:raise ValueError('baseline pending-share cost repair needs source relabeling')
    hashes={p.name:r._sha256(p) for p in folder.iterdir() if p.is_file() and p.name!='complete.json'}
    r._write_json(folder/'complete.json',dict(identity=identity,hashes=hashes))
    print(f"[D44] {name} CAGR={metrics['annualized_return']:.5f} DD={metrics['max_drawdown']:.5f} trimfills={metrics['trim_filled_orders']}",flush=True)
    return metrics


def path_risk_intervals(candidate,baseline,calendar):
    a=candidate.set_index(pd.to_datetime(candidate.trade_date)).equity.pct_change().reindex(calendar).to_numpy(float)
    b=baseline.set_index(pd.to_datetime(baseline.trade_date)).equity.pct_change().reindex(calendar).to_numpy(float)
    if not np.isfinite(a).all() or not np.isfinite(b).all():raise ValueError('risk bootstrap calendar gaps')
    def stats(x):
        equity=np.r_[1.,np.cumprod(1+x)];dd=float((1-equity/np.maximum.accumulate(equity)).max())
        cagr=equity[-1]**(252/len(x))-1
        return dd,cagr/dd if dd>0 else np.nan
    x,y=stats(a),stats(b);rng=np.random.default_rng(7);rows=[]
    length=min(60,len(a))
    for _ in range(1000):
        starts=rng.integers(0,len(a)-length+1,size=int(np.ceil(len(a)/length)))
        index=(starts[:,None]+np.arange(length)).ravel()[:len(a)]
        c,d=stats(a[index]),stats(b[index]);rows.append([c[0]-d[0],c[1]-d[1]])
    rows=np.array(rows)
    return dict(drawdown_delta=x[0]-y[0],drawdown_lower=np.quantile(rows[:,0],.025),drawdown_upper=np.quantile(rows[:,0],.975),
        calmar_delta=x[1]-y[1],calmar_lower=np.quantile(rows[:,1],.025),calmar_upper=np.quantile(rows[:,1],.975))


def analyze(rows,benchmark,calendar):
    summary=pd.DataFrame(rows);summary.to_csv(OUTPUT/'comparison.csv',index=False)
    curves={row['candidate_id']:pd.read_csv(OUTPUT/row['candidate_id']/'equity.csv') for row in rows}
    indexed=summary.set_index('candidate_id');intervals=[];risk_intervals=[];exposure_rows=[];cases=[];gates={}
    for scope in ['d23','top3']:
        base=scope+'_baseline';control=indexed.loc[base]
        curve=curves[base]
        exp=pd.read_csv(OUTPUT/base/'exposures.csv').set_index('trade_date').exposure
        returns=curve.set_index(curve.trade_date).equity.pct_change()
        market=benchmark.pct_change().reindex(pd.to_datetime(returns.index));market.index=returns.index
        exposure=exp.reindex(returns.index).shift(1).fillna(0.)
        matched=(1+market.fillna(0.)*exposure).cumprod()
        pd.DataFrame(dict(trade_date=returns.index,portfolio_return=returns.values,
            market_return=market.values,prior_exposure=exposure.values,exposure_matched_market=matched.values)).to_csv(
                OUTPUT/(scope+'_market_reference.csv'),index=False)
        good=returns.notna()&market.notna()
        beta=float(np.cov(returns[good],market[good],ddof=1)[0,1]/market[good].var())
        exposure_rows.append(dict(scope=scope,average_exposure=exp.mean(),market_beta=beta,
            market_total_return=float(benchmark.iloc[-1]/benchmark.iloc[0]-1),
            matched_market_total_return=float(matched.iloc[-1]-1),portfolio_total_return=control.total_return))
        for mode in ['risk25','placebo25']:
            name=scope+'_'+mode;row=indexed.loc[name]
            pre=curves[name].loc[pd.to_datetime(curves[name].trade_date).dt.year<2021]
            pd.testing.assert_frame_equal(pre,curve.loc[pd.to_datetime(curve.trade_date).dt.year<2021])
            delta=r.paired_log_returns(curves[name],curve)
            for period,lo,hi in PERIODS:
                cal=pd.DatetimeIndex([d for d in calendar if lo<=d.year<=hi])
                part=delta.loc[(delta.index.year>=lo)&(delta.index.year<=hi)]
                intervals.append(dict(candidate_id=name,period=period,**r.calendar_bootstrap(
                    part,cal,block_length=60,samples=1000,seed=7)))
                risk_intervals.append(dict(candidate_id=name,period=period,**path_risk_intervals(curves[name],curve,cal)))
            checks=dict(drawdown_drop2pp=row.max_drawdown<=control.max_drawdown-.02,
                return_sacrifice_at_most1pp=row.annualized_return>=control.annualized_return-.01,
                calmar_higher=row.calmar>control.calmar,at_least30_filled_trims=row.trim_filled_orders>=30)
            for segment in ['confirmation','final']:
                checks[segment+'_dd_not_worse']=row[segment+'_portfolio_max_drawdown']<=control[segment+'_portfolio_max_drawdown']
                checks[segment+'_return_within1pp']=row[segment+'_portfolio_annualized_return']>=control[segment+'_portfolio_annualized_return']-.01
            if mode=='risk25':
                placebo=indexed.loc[scope+'_placebo25']
                checks['calmar_not_worse_than_placebo']=row.calmar>=placebo.calmar
                checks['return_within1pp_placebo']=row.annualized_return>=placebo.annualized_return-.01
            gates[name]=dict(observation_candidate=bool(all(checks.values())),checks=checks,
                formal_upgrade=False,reason='retrospective results require independent review and forward evidence')
            original=pd.read_csv(OUTPUT/base/'trades.csv');actual=pd.read_csv(OUTPUT/name/'trades.csv')
            matched=actual.merge(original,on=['ts_code','entry_date'],validate='one_to_one',suffixes=('_candidate','_base'))
            matched['delta_pct']=matched.return_pct_candidate-matched.return_pct_base
            for side,part in [('helped',matched.nlargest(3,'delta_pct')),('hurt',matched.nsmallest(3,'delta_pct'))]:
                cases.extend(dict(candidate_id=name,side=side,ts_code=x.ts_code,entry_date=x.entry_date,
                    delta_pct=x.delta_pct,candidate_return_pct=x.return_pct_candidate,baseline_return_pct=x.return_pct_base)
                    for x in part.itertuples())
    for item,p in zip(intervals,r.holm_adjust([x['p_centered'] for x in intervals])):item['holm_p']=p
    pd.DataFrame(intervals).to_csv(OUTPUT/'intervals.csv',index=False)
    pd.DataFrame(risk_intervals).to_csv(OUTPUT/'risk_intervals.csv',index=False)
    pd.DataFrame(exposure_rows).to_csv(OUTPUT/'exposure_diagnostics.csv',index=False)
    pd.DataFrame(cases).to_csv(OUTPUT/'cases.csv',index=False)
    r._write_json(OUTPUT/'observation_gates.json',gates)
    return gates


def run(models_only=False):
    OUTPUT.mkdir(parents=True,exist_ok=True);started=time.perf_counter()
    models=prepare_models()
    if models_only:return
    prepared=prepare_execution();metadata=prepared[-1]
    code={n:r._sha256(Path(__file__).with_name(n)) for n in CODE}
    identity_data=dict(spec=r._sha256(OUTPUT/'SPEC.md'),code=code,metadata=metadata,
        source_hashes={str(p):r._sha256(p) for p in [D43/'manifest.json',D43/'panel.parquet',D42/'paths.parquet']})
    identity=hashlib.sha256(json.dumps(identity_data,sort_keys=True).encode()).hexdigest()
    r._write_json(OUTPUT/'trial_registry.json',dict(identity=identity,**identity_data,core_trials=ACCOUNT_MODES,
        pressure_trials=['d23_baseline_slip20','top3_baseline_slip20'],formal_strategy='unchanged D23'))
    rows=[]
    for scope,mode in ACCOUNT_MODES:
        rows.append(run_account(scope,mode,prepared,models,identity))
        r._write_json(OUTPUT/'run_status.json',dict(status='running',completed=[x['candidate_id'] for x in rows],seconds=time.perf_counter()-started))
    for scope in ['d23','top3']:rows.append(run_account(scope,'baseline',prepared,models,identity,stress=True))
    analyze(rows,prepared[6],prepared[7])
    r._write_json(OUTPUT/'run_status.json',dict(status='accounts_complete',identity=identity,
        completed=[x['candidate_id'] for x in rows],seconds=time.perf_counter()-started))
    print('[D44] all accounts complete',time.perf_counter()-started,flush=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--models-only',action='store_true')
    run(parser.parse_args().models_only)
