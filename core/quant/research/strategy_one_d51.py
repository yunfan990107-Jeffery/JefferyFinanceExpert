"""D51 indicator additions: sixteen new accounts, ten frozen references."""
from dataclasses import asdict,replace
from datetime import date
from pathlib import Path
import hashlib
import json
import time
import pandas as pd
from core.quant.research import strategy_one_d33_rank as r
from core.quant.research.indicator_add import IndicatorAdd,build_features,POLICIES
from core.quant.research.scaling_catalog import ScalingEngine
from core.quant.research.budgeted_add import AnchoredExitRules
from core.quant.research.exposure_matched_add import period_curve,period_metrics,PERIODS
from core.quant.research.strategy_one_d44 import verify_completed
from core.quant.research.strategy_one_d50 import account_path as d50_path,OUTPUT as D50,read_json,read_csv
from core.quant.research.execution_budget_review import verify_archive
from core.quant.data.repository import QuantRepository

OUTPUT=Path('research/backtests/2026-10-18-d51-indicator-add')
D46=Path('research/backtests/2026-10-17-d46-budgeted-add')
D49=Path('research/backtests/2026-10-18-d49-exposure-matched-add')
CONTROLS=('original10','half5','time_front','chandelier','legacy_ma3_10')
MODES=(*CONTROLS,*POLICIES)
REUSED={f'{m}_slip{bp}':d50_path(f'{m}_slip{bp}') for bp in (10,20) for m in CONTROLS[:-1]}
REUSED.update(legacy_ma3_10_slip10=D46/'d23_half_ma_cross',legacy_ma3_10_slip20=D49/'ma_cross_slip20')
CODE=('indicator_add.py','strategy_one_d51.py')


def account_path(name):
    pointer=OUTPUT/name/'source.json'
    return Path(read_json(pointer)['folder']) if pointer.exists() else OUTPUT/name


def build_provider(prepared,policy,costs):
    spec,bars,ranked,_,strong,*_=prepared
    frame=ranked.loc[ranked.entry_hit,['ts_code','trade_date','entry_hit','rank_score']].rename(
        columns={'entry_hit':r.HIT_COLUMN,'rank_score':r.SCORE_COLUMN})
    states={}
    rules=AnchoredExitRules(spec,frame,bars,params=r.FIXED_EXIT_PARAMS,states=states)
    raw=r._SignalExecutor(spec,frame,rules,costs)
    capped=r.RecentCohortPositionCap(r.RegimePositionCap(raw,strong),rule='any_loss')
    return IndicatorAdd(capped,raw=raw,states=states,policy=policy,strong_dates=strong,costs=costs),len(frame)


def run_account(mode,bp,prepared,identity):
    name=f'{mode}_slip{bp}';folder=OUTPUT/name;folder.mkdir(exist_ok=True)
    if verify_completed(folder,identity):
        print('[D51] verified cache',name,flush=True);return
    if any(folder.iterdir()):
        raise ValueError('preserve incomplete run before restarting: '+name)
    if name in REUSED:
        old=REUSED[name]
        r._write_json(folder/'source.json',dict(folder=str(old),files={p.name:r._sha256(p) for p in old.iterdir() if p.is_file()}))
        print('[D51] reuse',name,flush=True)
    else:
        costs=replace(r.CostModel.load_defaults(),slippage_rate=bp/10000)
        overlay,signals=build_provider(prepared,mode,costs)
        engine=ScalingEngine(prepared[1],1e6,costs,valuation_field='close',corporate_actions=prepared[5],cancelled=set(),observer=overlay)
        r._reset_order_counter();print('[D51] running',name,flush=True)
        result=engine.run(overlay)
        trades=r.add_signal_dates(r.closed_episode_rows(result.fills,result.corporate_actions),result.orders,result.fills)
        frames={k:pd.DataFrame([asdict(x) for x in v]) for k,v in [('fills',result.fills),('orders',result.orders)]}
        frames.update(trades=pd.DataFrame(trades),equity=result.equity_curve,exposures=pd.DataFrame(overlay.exposures),
            requests=pd.DataFrame(overlay.requests),initial_orders=pd.DataFrame(overlay.initial_orders),attempts=pd.DataFrame(engine.attempts),
            confirmations=pd.DataFrame(overlay.confirmations),setup_events=pd.DataFrame(overlay.setup_events),
            corporate_actions=pd.DataFrame([asdict(x) for x in result.corporate_actions],columns=['ts_code','effective_date','cash_amount','stock_shares']))
        for key,frame in frames.items():
            frame.to_csv(folder/(key+'.csv'),index=False)
        pd.DataFrame(overlay.samples).to_parquet(folder/'samples.parquet',index=False)
        dates={x.order_id:x.signal_date for x in result.orders}
        audit=dict(next_open=all(f.trade_date>dates[r.original_order_id(f.order_id)] for f in result.fills),
            buy_lots=all(f.quantity%costs.lot_size==0 for f in result.fills if f.side==r.OrderSide.BUY),
            min_cash=float(result.equity_curve.cash.min()),rejections=result.reject_counts,costs=costs.to_dict(),cost_repairs=engine.cost_repairs)
        if not audit['next_open'] or not audit['buy_lots'] or audit['min_cash']< -1e-6:
            raise ValueError('D51 execution invariant')
        r._write_json(folder/'audit.json',audit)
        metrics=r.compute_metrics(result.equity_curve,result.fills,decisions=result.decisions,corporate_actions=result.corporate_actions,benchmark=prepared[6])
        metrics.update(r.event_metrics(trades,signal_count=signals,buy_event_count=sum(f.side==r.OrderSide.BUY for f in result.fills)))
        r._write_json(folder/'metrics.json',metrics)
        if not r.execution_check(folder,len(trades)):
            raise ValueError('D51 execution check')
        print(f"[D51] {name} all-history CAGR={metrics['annualized_return']:.5f} DD={metrics['max_drawdown']:.5f}",flush=True)
    r._write_json(folder/'complete.json',dict(identity=identity,
        hashes={p.name:r._sha256(p) for p in folder.iterdir() if p.is_file() and p.name!='complete.json'}))


def summarize():
    rows=[];curves={};cases=[]
    for bp in (10,20):
        for mode in MODES:
            name=f'{mode}_slip{bp}';path=account_path(name)
            curve=pd.read_csv(path/'equity.csv');exp=pd.read_csv(path/'exposures.csv')
            fills=pd.read_csv(path/'fills.csv');trades=pd.read_csv(path/'trades.csv')
            curves[name]=period_curve(curve,2021,2026)
            for period,lo,hi in [('background',2016,2026),*PERIODS]:
                ex=exp.loc[pd.to_datetime(exp.trade_date).dt.year.between(lo,hi)]
                fs=fills.loc[pd.to_datetime(fills.trade_date).dt.year.between(lo,hi)]
                ts=trades.loc[pd.to_datetime(trades.entry_date).dt.year.between(lo,hi)]
                added=fs.reason.fillna('').str.startswith(('d50_add_','d46_add_'))
                rows.append(dict(candidate_id=name,policy=mode,slippage_bp=bp,period=period,**period_metrics(curve,lo,hi),
                    average_exposure=float(ex.exposure.mean()),actual_adds=int(added.sum()),closed_episodes=len(ts),
                    win_rate=float(ts.net_pnl.gt(0).mean()),mean_event_return=float(ts.return_pct.mean()),
                    cash_rejections=read_json(path/'audit.json')['rejections'].get('insufficient_cash',0),
                    fees=float(fs[['commission','stamp_duty','transfer_fee']].sum().sum())))
                cases.extend(dict(candidate_id=name,period=period,case=label,**item) for label,part in
                    [('winner',ts.nlargest(3,'net_pnl')),('loser',ts.nsmallest(3,'net_pnl'))]
                    for item in part[['ts_code','entry_date','exit_date','net_pnl','return_pct']].to_dict('records'))
    table=pd.DataFrame(rows);table.to_csv(OUTPUT/'comparison.csv',index=False)
    pd.DataFrame(cases).to_csv(OUTPUT/'cases.csv',index=False)
    intervals=[]
    for bp in (10,20):
        for mode in POLICIES:
            name=f'{mode}_slip{bp}'
            for reference in ('half5','time_front'):
                ref=f'{reference}_slip{bp}';delta=r.paired_log_returns(curves[name],curves[ref])
                for period,lo,hi in PERIODS:
                    values=delta.loc[(delta.index.year>=lo)&(delta.index.year<=hi)]
                    intervals.append(dict(candidate_id=name,reference=ref,period=period,
                        **r.calendar_bootstrap(values,values.index,block_length=60,samples=1000,seed=7)))
    for row,p in zip(intervals,r.holm_adjust([x['p_centered'] for x in intervals])):
        row['holm_p']=p
    pd.DataFrame(intervals).to_csv(OUTPUT/'intervals.csv',index=False)
    index=table.set_index(['candidate_id','period']);gates={}
    for mode in POLICIES:
        checks={};alpha={}
        for bp in (10,20):
            name=f'{mode}_slip{bp}';a=index.loc[(name,'full')];b=index.loc[(f'time_front_slip{bp}','full')]
            checks.update({f'{bp}_'+k:bool(v) for k,v in dict(cagr10=a.annualized_return>=.10,dd15=a.max_drawdown<=.15,
                calmar_not_worse=a.calmar>=b.calmar,tail_not_worse=a.expected_shortfall5>=b.expected_shortfall5,
                final_positive=index.loc[(name,'2025-2026'),'total_return']>0,enough_adds=a.actual_adds>=50).items()})
            contrast=next(x for x in intervals if x['candidate_id']==name and x['reference']==f'time_front_slip{bp}' and x['period']=='full')
            alpha[f'{bp}_exposure_within2pp']=bool(abs(a.average_exposure-b.average_exposure)<=.02)
            alpha[f'{bp}_statistical_support']=bool(contrast['lower']>0 and contrast['holm_p']<.05)
        gates[mode]=dict(observation_candidate=all(checks.values()),checks=checks,alpha_supported=all(alpha.values()),alpha_checks=alpha,formal_upgrade=False)
    r._write_json(OUTPUT/'observation_gates.json',gates)


def run():
    if (OUTPUT/'manifest.json').exists():
        print('[D51] immutable archive',verify_archive(OUTPUT));return
    started=time.perf_counter();OUTPUT.mkdir(parents=True,exist_ok=True)
    verify_archive(D50);verify_archive(D49)
    prepared=list(r._prepare(r.QuantSettings.from_env()))
    columns=['ts_code','trade_date','continuous_close','volume_shares']
    repo=QuantRepository(r.QuantSettings.from_env().db_path,read_only=True)
    try:
        warm=repo.load_standard_bars(date(2015,1,1),date(2015,12,31),sorted(prepared[1].ts_code.unique()))[columns]
        if repo.data_version()!=prepared[-1]['database_version']:
            raise ValueError('database changed while preparing indicators')
    finally:
        repo.close()
    history=pd.concat([warm,prepared[1][columns]],ignore_index=True)
    print('[D51] computing warmed causal confirmation indicators',flush=True)
    features=build_features(history)
    prepared[1]=prepared[1].merge(features,on=['ts_code','trade_date'],how='left',validate='one_to_one')
    if not prepared[1].ma_cross.equals(prepared[1].ind_ma) or not prepared[1].macd_cross.equals(prepared[1].ind_macd):
        raise ValueError('warmed MA/MACD definitions drift from frozen state')
    input_path=OUTPUT/'feature_input.parquet'
    if input_path.exists():
        pd.testing.assert_frame_equal(pd.read_parquet(input_path),history,check_dtype=False)
    else:
        history.to_parquet(input_path,index=False)
    dependencies=read_json(D46/'trial_registry.json')['dependencies']
    for path,digest in dependencies.items():
        if r._sha256(Path(path))!=digest:
            raise ValueError('frozen dependency drift')
    data=dict(spec=r._sha256(OUTPUT/'SPEC.md'),metadata=prepared[-1],dependencies=dependencies,
        feature_input_sha256=r._sha256(input_path),sources={str(p/'manifest.json'):r._sha256(p/'manifest.json') for p in (D50,D49)},
        code={str(Path(__file__).with_name(n)):r._sha256(Path(__file__).with_name(n)) for n in CODE})
    identity=hashlib.sha256(json.dumps(data,sort_keys=True).encode()).hexdigest()
    registry=OUTPUT/'trial_registry.json'
    if registry.exists() and read_json(registry)['identity']!=identity:
        raise ValueError('D51 registered identity drift')
    names=[f'{m}_slip{bp}' for bp in (10,20) for m in MODES]
    r._write_json(registry,dict(identity=identity,**data,trials=names,production='unchanged D23/v3'))
    r._write_json(OUTPUT/'strong_dates.json',[str(d) for d in sorted(prepared[4])])
    done=[]
    for bp in (10,20):
        for mode in MODES:
            run_account(mode,bp,prepared,identity);done.append(f'{mode}_slip{bp}')
            r._write_json(OUTPUT/'run_status.json',dict(status='running',completed=done,seconds=time.perf_counter()-started))
    codes=set()
    for name in names:
        codes.update(pd.read_csv(account_path(name)/'orders.csv').ts_code)
    columns=['ts_code','trade_date','open','low','close','continuous_close','volume_shares','ordinal','ma5','ma20','atr14',
        'is_entry_eligible','is_st_approx','is_tradable',*[c for c in features if c.startswith('ind_')]]
    prepared[1].loc[prepared[1].ts_code.isin(codes),columns].to_parquet(OUTPUT/'audit_quotes.parquet',index=False)
    summarize()
    r._write_json(OUTPUT/'run_status.json',dict(status='accounts_complete',identity=identity,completed=done,seconds=time.perf_counter()-started))
    print('[D51] accounts complete',time.perf_counter()-started,flush=True)


if __name__=='__main__':
    run()
