"""D50 fixed twelve scaling mechanisms, three controls, two execution costs."""
from dataclasses import asdict, replace
from pathlib import Path
import hashlib
import json
import time
import numpy as np
import pandas as pd
from core.quant.research import strategy_one_d33_rank as r
from core.quant.research.budgeted_add import AnchoredExitRules
from core.quant.research.scaling_catalog import ScalingCatalog, ScalingEngine, enrich_quotes, POLICIES, CONTROLS
from core.quant.research.exposure_matched_add import period_curve, period_metrics, PERIODS
from core.quant.research.strategy_one_d44 import verify_completed
from core.quant.research.execution_budget_review import verify_archive

OUTPUT=Path('research/backtests/2026-10-18-d50-scaling-catalog')
D46=Path('research/backtests/2026-10-17-d46-budgeted-add')
D48=Path('research/backtests/2026-10-18-d48-execution-budget')
MODES=(*CONTROLS,*POLICIES)
REUSED={f'original10_slip{bp}':D48/f'baseline_slip{bp}' for bp in (10,20)}
CODE=('scaling_catalog.py','strategy_one_d50.py')


def read_json(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def account_path(name):
    path=OUTPUT/name/'source.json'
    return Path(read_json(path)['folder']) if path.exists() else OUTPUT/name


def read_csv(path,columns=()):
    try:
        return pd.read_csv(path)
    except pd.errors.EmptyDataError:
        return pd.DataFrame(columns=columns)


def build_provider(prepared,mode,costs):
    spec,bars,ranked,_,strong,*_=prepared
    frame=ranked.loc[ranked.entry_hit,['ts_code','trade_date','entry_hit','rank_score']].rename(
        columns={'entry_hit':r.HIT_COLUMN,'rank_score':r.SCORE_COLUMN})
    states={}
    rules=AnchoredExitRules(spec,frame,bars,params=r.FIXED_EXIT_PARAMS,states=states)
    raw=r._SignalExecutor(spec,frame,rules,costs)
    capped=r.RecentCohortPositionCap(r.RegimePositionCap(raw,strong),rule='any_loss')
    return ScalingCatalog(capped,raw=raw,states=states,mode=mode,strong_dates=strong,costs=costs),len(frame)


def run_account(mode,bp,prepared,identity):
    name=f'{mode}_slip{bp}';folder=OUTPUT/name;folder.mkdir(exist_ok=True)
    if verify_completed(folder,identity):
        print('[D50] verified cache',name,flush=True);return
    if any(folder.iterdir()):
        raise ValueError('incomplete account requires explicit invalid-run preservation: '+name)
    if name in REUSED:
        old=REUSED[name]
        r._write_json(folder/'source.json',dict(folder=str(old),files={p.name:r._sha256(p) for p in old.iterdir() if p.is_file()}))
        print('[D50] reuse',name,flush=True)
    else:
        started=time.perf_counter()
        costs=replace(r.CostModel.load_defaults(),slippage_rate=bp/10000)
        overlay,signals=build_provider(prepared,mode,costs)
        engine=ScalingEngine(prepared[1],1e6,costs,valuation_field='close',corporate_actions=prepared[5],
            cancelled=set(),observer=overlay)
        r._reset_order_counter();print('[D50] running',name,flush=True)
        result=engine.run(overlay)
        trades=r.add_signal_dates(r.closed_episode_rows(result.fills,result.corporate_actions),result.orders,result.fills)
        frames={key:pd.DataFrame([asdict(x) for x in values]) for key,values in [('fills',result.fills),('orders',result.orders)]}
        frames.update(trades=pd.DataFrame(trades),equity=result.equity_curve,exposures=pd.DataFrame(overlay.exposures),
            requests=pd.DataFrame(overlay.requests),initial_orders=pd.DataFrame(overlay.initial_orders),
            attempts=pd.DataFrame(engine.attempts),corporate_actions=pd.DataFrame([asdict(x) for x in result.corporate_actions],
                columns=['ts_code','effective_date','cash_amount','stock_shares']))
        for key,frame in frames.items():
            frame.to_csv(folder/(key+'.csv'),index=False)
        pd.DataFrame(overlay.samples).to_parquet(folder/'samples.parquet',index=False)
        dates={o.order_id:o.signal_date for o in result.orders}
        audit=dict(next_open=all(f.trade_date>dates[r.original_order_id(f.order_id)] for f in result.fills),
            buy_lots=all(f.quantity%costs.lot_size==0 for f in result.fills if f.side==r.OrderSide.BUY),
            min_cash=float(result.equity_curve.cash.min()),rejections=result.reject_counts,costs=costs.to_dict(),
            cost_repairs=engine.cost_repairs)
        if not audit['next_open'] or not audit['buy_lots'] or audit['min_cash']<-1e-6:
            raise ValueError('D50 execution constraints')
        r._write_json(folder/'audit.json',audit)
        metrics=r.compute_metrics(result.equity_curve,result.fills,decisions=result.decisions,
            corporate_actions=result.corporate_actions,benchmark=prepared[6])
        metrics.update(r.event_metrics(trades,signal_count=signals,buy_event_count=sum(f.side==r.OrderSide.BUY for f in result.fills)))
        r._write_json(folder/'metrics.json',metrics)
        if not r.execution_check(folder,len(trades)):
            raise ValueError('D50 standard execution check')
        print(f"[D50] {name} background CAGR={metrics['annualized_return']:.5f} DD={metrics['max_drawdown']:.5f} ({time.perf_counter()-started:.1f}s)",flush=True)
    r._write_json(folder/'complete.json',dict(identity=identity,
        hashes={p.name:r._sha256(p) for p in folder.iterdir() if p.is_file() and p.name!='complete.json'}))


def summarize():
    rows=[];curves={};cases=[];early=[]
    for bp in (10,20):
        for mode in MODES:
            name=f'{mode}_slip{bp}';path=account_path(name)
            curve=pd.read_csv(path/'equity.csv');exposures=pd.read_csv(path/'exposures.csv')
            trades=pd.read_csv(path/'trades.csv');fills=pd.read_csv(path/'fills.csv')
            curves[name]=period_curve(curve,2021,2026)
            audit=read_json(path/'audit.json')
            sample_path=path/'samples.parquet'
            samples=pd.read_parquet(sample_path) if sample_path.exists() else None
            for period,lo,hi in [('background',2016,2026),*PERIODS]:
                exp=exposures.loc[pd.to_datetime(exposures.trade_date).dt.year.between(lo,hi)]
                episodes=trades.loc[pd.to_datetime(trades.entry_date).dt.year.between(lo,hi)]
                fs=fills.loc[pd.to_datetime(fills.trade_date).dt.year.between(lo,hi)]
                added=fs.loc[fs.reason.str.startswith('d50_add_')]
                trimmed=fs.loc[fs.reason.str.startswith('d50_trim_')]
                fee_cols=['commission','stamp_duty','transfer_fee']
                rows.append(dict(candidate_id=name,policy=mode,slippage_bp=bp,period=period,
                    **period_metrics(curve,lo,hi),average_exposure=float(exp.exposure.mean()),
                    actual_adds=len(added),actual_trims=len(trimmed),fills=len(fs),
                    fees=float(fs[fee_cols].sum().sum()),closed_episodes=len(episodes),
                    win_rate=float(episodes.net_pnl.gt(0).mean()),mean_event_return=float(episodes.return_pct.mean()),
                    cash_rejections=audit['rejections'].get('insufficient_cash',0),
                    biggest_positive_pnl=float(episodes.net_pnl.max()),top5_positive_pnl=float(episodes.nlargest(5,'net_pnl').net_pnl.sum())))
                cases.extend(dict(candidate_id=name,period=period,case=kind,**x) for kind,selected in
                    [('winner',episodes.nlargest(3,'net_pnl')),('loser',episodes.nsmallest(3,'net_pnl'))]
                    for x in selected[['ts_code','entry_date','exit_date','net_pnl','return_pct']].to_dict('records'))
                if samples is not None:
                    selected=samples.loc[pd.to_datetime(samples.entry_date).dt.year.between(lo,hi)]
                    for age in (1,5,10):
                        v=selected.loc[selected.age.eq(age),'episode_pnl']
                        early.append(dict(candidate_id=name,period=period,age=age,open_episodes=len(v),
                            mean_open_pnl_nav=float(v.mean()),q05_open_pnl_nav=float(v.quantile(.05)),
                            label='open survivors only; excludes already closed pnl; not full-cohort loss rate'))
    table=pd.DataFrame(rows)
    for key,group in table.groupby(['slippage_bp','period']):
        for idx,a in group.iterrows():
            dominated=((group.annualized_return>=a.annualized_return)&(group.max_drawdown<=a.max_drawdown)&
                ((group.annualized_return>a.annualized_return)|(group.max_drawdown<a.max_drawdown))).any()
            table.loc[idx,'pareto']=not bool(dominated)
    table.to_csv(OUTPUT/'comparison.csv',index=False)
    pd.DataFrame(cases).to_csv(OUTPUT/'cases.csv',index=False)
    pd.DataFrame(early).to_csv(OUTPUT/'early_open_risk.csv',index=False)
    intervals=[]
    for bp in (10,20):
        reference=f'half5_slip{bp}'
        for mode in POLICIES:
            name=f'{mode}_slip{bp}';delta=r.paired_log_returns(curves[name],curves[reference])
            for period,lo,hi in PERIODS:
                values=delta.loc[(delta.index.year>=lo)&(delta.index.year<=hi)]
                intervals.append(dict(candidate_id=name,reference=reference,period=period,
                    **r.calendar_bootstrap(values,values.index,block_length=60,samples=1000,seed=7)))
    for row,p in zip(intervals,r.holm_adjust([x['p_centered'] for x in intervals])):
        row['holm_p']=p
    pd.DataFrame(intervals).to_csv(OUTPUT/'intervals.csv',index=False)
    indexed=table.set_index(['candidate_id','period']);gates={}
    for mode in POLICIES:
        checks={}
        for bp in (10,20):
            name=f'{mode}_slip{bp}';a=indexed.loc[(name,'full')];b=indexed.loc[(f'half5_slip{bp}','full')]
            final=indexed.loc[(name,'2025-2026')]
            checks.update({f'{bp}_'+k:bool(v) for k,v in dict(cagr10=a.annualized_return>=.10,
                dd15=a.max_drawdown<=.15,tail_not_worse=a.expected_shortfall5>=b.expected_shortfall5,
                calmar_not_worse=a.calmar>=b.calmar,final_positive=final.total_return>0,
                enough_actions=a.actual_adds+a.actual_trims>=50).items()})
        gates[mode]=dict(conservative_observation=all(checks.values()),checks=checks,formal_upgrade=False)
    r._write_json(OUTPUT/'observation_gates.json',gates)


def run():
    if (OUTPUT/'manifest.json').exists():
        print('[D50] immutable archive verified',verify_archive(OUTPUT));return
    OUTPUT.mkdir(parents=True,exist_ok=True);started=time.perf_counter()
    verify_archive(D48)
    prepared=list(r._prepare(r.QuantSettings.from_env()))
    prepared[1]=enrich_quotes(prepared[1])
    dependencies=read_json(D46/'trial_registry.json')['dependencies']
    for path,digest in dependencies.items():
        if r._sha256(Path(path))!=digest:
            raise ValueError('frozen dependency drift')
    sources={str(D48/'manifest.json'):r._sha256(D48/'manifest.json')}
    identity_data=dict(spec=r._sha256(OUTPUT/'SPEC.md'),metadata=prepared[-1],dependencies=dependencies,sources=sources,
        code={str(Path(__file__).with_name(n)):r._sha256(Path(__file__).with_name(n)) for n in CODE})
    identity=hashlib.sha256(json.dumps(identity_data,sort_keys=True).encode()).hexdigest()
    registry=OUTPUT/'trial_registry.json'
    if registry.exists() and read_json(registry)['identity']!=identity:
        raise ValueError('D50 registry identity changed: preserve invalid run before restarting')
    names=[f'{m}_slip{bp}' for bp in (10,20) for m in MODES]
    r._write_json(registry,dict(identity=identity,**identity_data,trials=names,production='unchanged D23/v3'))
    r._write_json(OUTPUT/'strong_dates.json',[str(d) for d in sorted(prepared[4])])
    completed=[]
    for bp in (10,20):
        for mode in MODES:
            run_account(mode,bp,prepared,identity);completed.append(f'{mode}_slip{bp}')
            r._write_json(OUTPUT/'run_status.json',dict(status='running',completed=completed,seconds=time.perf_counter()-started))
    codes=set()
    for name in names:
        codes.update(pd.read_csv(account_path(name)/'orders.csv').ts_code)
    columns=['ts_code','trade_date','open','close','continuous_close','ordinal','ma5','ma20','atr14',
        'prior_close10_high','is_entry_eligible','is_st_approx','is_tradable']
    prepared[1].loc[prepared[1].ts_code.isin(codes),columns].to_parquet(OUTPUT/'audit_quotes.parquet',index=False)
    summarize()
    r._write_json(OUTPUT/'run_status.json',dict(status='accounts_complete',identity=identity,
        completed=completed,seconds=time.perf_counter()-started))
    print('[D50] accounts complete',time.perf_counter()-started,flush=True)


if __name__=='__main__':
    run()
