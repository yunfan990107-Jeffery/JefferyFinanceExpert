"""D49: four frozen references, six new causal exposure-control accounts."""
from dataclasses import asdict,replace
from pathlib import Path
import hashlib
import json
import time
import numpy as np
import pandas as pd
from core.quant.research import strategy_one_d33_rank as r
from core.quant.research.budgeted_add import AnchoredExitRules,BudgetedAddExecutor
from core.quant.research.execution_budget import ExecutionBudget,BudgetAuditEngine
from core.quant.research.exposure_matched_add import AnnualWeightExecutor,annual_weights,period_curve,period_metrics,PERIODS
from core.quant.research.strategy_one_d44 import verify_completed
from core.quant.research.execution_budget_review import verify_archive
from core.quant.research.strategy_one_d47_audit import verify_manifest

OUTPUT = Path('research/backtests/2026-10-18-d49-exposure-matched-add')
D46 = Path('research/backtests/2026-10-17-d46-budgeted-add')
D48 = Path('research/backtests/2026-10-18-d48-execution-budget')
MODES = ('original','fixed5','ma_cross','match_fixed5','match_ma_cross')
CODE = ('exposure_matched_add.py','strategy_one_d49.py')
REUSED = {'original_slip10':D48/'baseline_slip10','original_slip20':D48/'baseline_slip20',
    'fixed5_slip10':D46/'d23_half_fixed5','ma_cross_slip10':D46/'d23_half_ma_cross'}


def read_json(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def account_path(name):
    source = OUTPUT/name/'source.json'
    return Path(read_json(source)['folder']) if source.exists() else OUTPUT/name


def build_provider(prepared,mode,costs,weights):
    spec,bars,ranked,_,strong,*_ = prepared
    frame = ranked.loc[ranked.entry_hit,['ts_code','trade_date','entry_hit','rank_score']].rename(
        columns={'entry_hit':r.HIT_COLUMN,'rank_score':r.SCORE_COLUMN})
    states = {}
    rules = AnchoredExitRules(spec,frame,bars,params=r.FIXED_EXIT_PARAMS,states=states)
    raw = r._SignalExecutor(spec,frame,rules,costs)
    capped = r.RecentCohortPositionCap(r.RegimePositionCap(raw,strong),rule='any_loss')
    if mode.startswith('match_'):
        controller = AnnualWeightExecutor(capped,raw=raw,weights=weights[mode])
        return ExecutionBudget(controller,'baseline',costs),controller,len(frame)
    overlay = BudgetedAddExecutor(capped,raw=raw,states=states,mode='half_'+mode,strong_dates=strong,costs=costs)
    return overlay,None,len(frame)


def run_account(mode,bp,prepared,weights,identity):
    name = f'{mode}_slip{bp}'; folder = OUTPUT/name; folder.mkdir(exist_ok=True)
    if verify_completed(folder,identity):
        print('[D49] verified cache',name,flush=True); return
    if name in REUSED:
        old = REUSED[name]
        r._write_json(folder/'source.json',dict(folder=str(old),files={f:r._sha256(old/f) for f in
            ['equity.csv','fills.csv','orders.csv','corporate_actions.csv','exposures.csv','trades.csv','audit.json','complete.json']}))
        print('[D49] reuse',name,str(old),flush=True)
    else:
        costs = replace(r.CostModel.load_defaults(),slippage_rate=bp/10000)
        overlay,controller,signals = build_provider(prepared,mode,costs,weights)
        engine = BudgetAuditEngine(prepared[1],1e6,costs,valuation_field='close',corporate_actions=prepared[5],cancelled=set())
        r._reset_order_counter(); print('[D49] running',name,flush=True)
        result = engine.run(overlay)
        trades = r.add_signal_dates(r.closed_episode_rows(result.fills,result.corporate_actions),result.orders,result.fills)
        frames = {key:pd.DataFrame([asdict(x) for x in values]) for key,values in [('fills',result.fills),('orders',result.orders)]}
        frames.update(trades=pd.DataFrame(trades),equity=result.equity_curve,exposures=pd.DataFrame(overlay.exposures),
            attempts=pd.DataFrame(engine.attempts),corporate_actions=pd.DataFrame([asdict(x) for x in result.corporate_actions],
                columns=['ts_code','effective_date','cash_amount','stock_shares']))
        if controller is not None:
            frames.update(context=pd.DataFrame(controller.context),source_orders=pd.DataFrame(overlay.source_orders),
                budget_requests=pd.DataFrame(overlay.requests),batches=pd.DataFrame(overlay.batches))
        else:
            pd.DataFrame(overlay.samples).to_parquet(folder/'samples.parquet',index=False)
            frames.update(requests=pd.DataFrame(overlay.requests),initial_orders=pd.DataFrame(overlay.initial_orders))
        for key,frame in frames.items():
            frame.to_csv(folder/(key+'.csv'),index=False)
        dates = {o.order_id:o.signal_date for o in result.orders}
        audit = dict(next_open=all(f.trade_date > dates[r.original_order_id(f.order_id)] for f in result.fills),
            buy_lots=all(f.quantity%costs.lot_size == 0 for f in result.fills if f.side == r.OrderSide.BUY),
            min_cash=float(result.equity_curve.cash.min()),rejections=result.reject_counts,costs=costs.to_dict(),cost_repairs=engine.cost_repairs)
        if not audit['next_open'] or not audit['buy_lots'] or audit['min_cash'] < -1e-6:
            raise ValueError('D49 execution constraints')
        r._write_json(folder/'audit.json',audit)
        metrics = r.compute_metrics(result.equity_curve,result.fills,decisions=result.decisions,
            corporate_actions=result.corporate_actions,benchmark=prepared[6])
        metrics.update(r.event_metrics(trades,signal_count=signals,buy_event_count=sum(f.side == r.OrderSide.BUY for f in result.fills)))
        r._write_json(folder/'metrics.json',metrics)
        if not r.execution_check(folder,len(trades)):
            raise ValueError('D49 standard execution audit')
        print(f"[D49] {name} background CAGR={metrics['annualized_return']:.5f} DD={metrics['max_drawdown']:.5f}",flush=True)
    r._write_json(folder/'complete.json',dict(identity=identity,
        hashes={p.name:r._sha256(p) for p in folder.iterdir() if p.is_file() and p.name != 'complete.json'}))


def summarize():
    rows,curves,winners = [],{},[]
    for bp in [10,20]:
        for mode in MODES:
            name = f'{mode}_slip{bp}'; path = account_path(name)
            curve = pd.read_csv(path/'equity.csv'); exposures = pd.read_csv(path/'exposures.csv')
            trades = pd.read_csv(path/'trades.csv'); fills = pd.read_csv(path/'fills.csv')
            audit = read_json(path/'audit.json')
            curves[name] = period_curve(curve,2021,2026)
            for period,lo,hi in PERIODS:
                exp = exposures.loc[pd.to_datetime(exposures.trade_date).dt.year.between(lo,hi)]
                episodes = trades.loc[pd.to_datetime(trades.entry_date).dt.year.between(lo,hi)]
                added = fills.loc[fills.reason.str.startswith('d46_add_') & pd.to_datetime(fills.trade_date).dt.year.between(lo,hi)]
                positives = episodes.loc[episodes.net_pnl.gt(0)].nlargest(5,'net_pnl')
                rows.append(dict(candidate_id=name,policy=mode,slippage_bp=bp,period=period,
                    **period_metrics(curve,lo,hi),average_exposure=float(exp.exposure.mean()),market_value_days=float(exp.market_value.sum()),
                    cost_value_days=float(exp.cost_value.sum()) if 'cost_value' in exp else np.nan,
                    actual_adds=len(added),closed_episodes=len(episodes),win_rate=float(episodes.net_pnl.gt(0).mean()),
                    mean_event_return=float(episodes.return_pct.mean()),cash_rejections=audit['rejections'].get('insufficient_cash',0),
                    biggest_positive_pnl=float(positives.net_pnl.max()),top5_positive_pnl=float(positives.net_pnl.sum())))
                winners.extend(dict(candidate_id=name,period=period,ts_code=x.ts_code,entry_date=x.entry_date,
                    exit_date=x.exit_date,return_pct=x.return_pct,net_pnl=x.net_pnl) for x in positives.itertuples())
    table = pd.DataFrame(rows); table.to_csv(OUTPUT/'comparison.csv',index=False)
    pd.DataFrame(winners).to_csv(OUTPUT/'winner_cases.csv',index=False)
    intervals = []
    for bp in [10,20]:
        for candidate,reference in [('fixed5','match_fixed5'),('ma_cross','match_ma_cross'),('ma_cross','fixed5')]:
            name,ref = f'{candidate}_slip{bp}',f'{reference}_slip{bp}'
            delta = r.paired_log_returns(curves[name],curves[ref])
            for period,lo,hi in PERIODS:
                values = delta.loc[delta.index.year.to_series(index=delta.index).between(lo,hi)]
                intervals.append(dict(candidate_id=name,reference=ref,period=period,
                    **r.calendar_bootstrap(values,values.index,block_length=60,samples=1000,seed=7)))
    for item,p in zip(intervals,r.holm_adjust([x['p_centered'] for x in intervals])):
        item['holm_p'] = p
    pd.DataFrame(intervals).to_csv(OUTPUT/'intervals.csv',index=False)
    indexed = table.set_index(['candidate_id','period']); gates = {}
    for mode in ['fixed5','ma_cross']:
        checks = {}
        for bp in [10,20]:
            name,ref = f'{mode}_slip{bp}',f'match_{mode}_slip{bp}'
            for period,_,_ in PERIODS:
                a,b = indexed.loc[(name,period)],indexed.loc[(ref,period)]
                checks.update({f'{bp}_{period}_'+key:bool(value) for key,value in dict(
                    exposure_within2pp=abs(a.average_exposure-b.average_exposure)<=.02,
                    return_higher05pp=a.annualized_return>=b.annualized_return+.005,
                    drawdown_within05pp=a.max_drawdown<=b.max_drawdown+.005).items()})
            a,b = indexed.loc[(name,'full')],indexed.loc[(ref,'full')]
            interval = next(x for x in intervals if x['candidate_id']==name and x['reference']==ref and x['period']=='full')
            checks.update({f'{bp}_'+key:bool(value) for key,value in dict(at_least50_adds=a.actual_adds>=50,
                calmar_not_worse=a.calmar>=b.calmar,downside_tail_not_worse=a.expected_shortfall5>=b.expected_shortfall5,
                statistical_support=interval['lower']>0 and interval['holm_p']<.05).items()})
        gates[mode] = dict(observation_candidate=all(checks.values()),checks=checks,formal_upgrade=False)
    r._write_json(OUTPUT/'observation_gates.json',gates)


def run():
    if (OUTPUT/'manifest.json').exists():
        print('[D49] sealed archive verified',verify_archive(OUTPUT)); return
    OUTPUT.mkdir(parents=True,exist_ok=True); started = time.perf_counter()
    verify_manifest(D46); verify_archive(D48)
    baseline = pd.read_csv(D46/'d23_full10/exposures.csv'); weights,training = {},[]
    for mode in ['fixed5','ma_cross']:
        frame = annual_weights(pd.read_csv(D46/('d23_half_'+mode)/'exposures.csv'),baseline,range(2021,2027))
        frame['policy'] = 'match_'+mode; training.append(frame)
        weights['match_'+mode] = dict(zip(frame.year.astype(int),frame.weight.astype(float)))
    pd.concat(training,ignore_index=True).to_csv(OUTPUT/'annual_weights.csv',index=False)
    prepared = r._prepare(r.QuantSettings.from_env())
    dependencies = read_json(D46/'trial_registry.json')['dependencies']
    for name,digest in dependencies.items():
        if r._sha256(Path(name)) != digest:
            raise ValueError('D46 dependency drift')
    sources = {str(path):r._sha256(path) for path in [D46/'manifest.json',D48/'manifest.json',
        *[D46/name/'exposures.csv' for name in ['d23_full10','d23_half_fixed5','d23_half_ma_cross']]]}
    identity_data = dict(spec=r._sha256(OUTPUT/'SPEC.md'),metadata=prepared[-1],dependencies=dependencies,sources=sources,
        code={str(Path(__file__).with_name(n)):r._sha256(Path(__file__).with_name(n)) for n in CODE},
        annual_weights_sha256=r._sha256(OUTPUT/'annual_weights.csv'))
    identity = hashlib.sha256(json.dumps(identity_data,sort_keys=True).encode()).hexdigest()
    names = [f'{m}_slip{bp}' for bp in [10,20] for m in MODES]
    r._write_json(OUTPUT/'trial_registry.json',dict(identity=identity,**identity_data,trials=names,production='unchanged D23/v3'))
    r._write_json(OUTPUT/'strong_dates.json',[str(d) for d in sorted(prepared[4])])
    completed = []
    for bp in [10,20]:
        for mode in MODES:
            run_account(mode,bp,prepared,weights,identity); completed.append(f'{mode}_slip{bp}')
            r._write_json(OUTPUT/'run_status.json',dict(status='running',completed=completed,seconds=time.perf_counter()-started))
    codes = set()
    for name in names:
        codes.update(pd.read_csv(account_path(name)/'orders.csv').ts_code)
    columns = ['ts_code','trade_date','open','close','continuous_close','ordinal','ma5','ma20','ma_cross',
        'is_entry_eligible','is_st_approx','is_tradable']
    prepared[1].loc[prepared[1].ts_code.isin(codes),columns].to_parquet(OUTPUT/'audit_quotes.parquet',index=False)
    summarize()
    r._write_json(OUTPUT/'run_status.json',dict(status='accounts_complete',identity=identity,completed=completed,seconds=time.perf_counter()-started))
    print('[D49] accounts complete',time.perf_counter()-started,flush=True)


if __name__ == '__main__':
    run()
