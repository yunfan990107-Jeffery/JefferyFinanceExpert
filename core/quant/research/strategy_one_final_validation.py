"""D56 bounded final audit: two candidates, four fixed diagnostic replays.

Run from the project root. Does not mutate prior archives or production rules.
"""
from __future__ import annotations

from dataclasses import asdict, replace
from datetime import date
import hashlib
import json
from pathlib import Path
import time

import pandas as pd

from core.quant.research import strategy_one_d33_rank as r
from core.quant.research import strategy_one_d49 as d49
from core.quant.research.strategy_one_d48 import build_provider as original_provider
from core.quant.research.strategy_one_d51 import build_provider as ma_provider, account_path as d51_account
from core.quant.research.execution_budget import BudgetAuditEngine
from core.quant.research.scaling_catalog import ScalingEngine
from core.quant.research.exposure_matched_add import annual_weights, PERIODS
from core.quant.research.execution_budget_review import verify_archive
from core.quant.research.final_validation import (
    SkipEntry, align_exposures, benchmark_levels, index_diagnostic, summarize_curve, winner_dependence,
)

OUTPUT = Path('research/backtests/2026-10-19-d56-final-validation')
SPEC = OUTPUT/'SPEC.md'
D51 = Path('research/backtests/2026-10-18-d51-indicator-add')
REFERENCES = {f'{version}_slip{bp}': d51_account(f'{mode}_slip{bp}')
              for version,mode in [('D23','original10'),('MA5_20','ma_cross')] for bp in (10,20)}
NEW_ACCOUNTS = ('match_ma_cross_slip10','match_ma_cross_slip20',
                'D23_miss_winner_slip10','MA5_20_miss_winner_slip10')


def read_json(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def read_csv(path):
    return pd.read_csv(path, float_precision='round_trip')


def winner_entry(trades):
    row = trades.sort_values(['net_pnl','ts_code','signal_date'], ascending=[False,True,True]).iloc[0]
    return str(row.ts_code), date.fromisoformat(str(row.signal_date))


def account_path(name):
    return REFERENCES[name] if name in REFERENCES else OUTPUT/name


def _save_result(folder, result, provider, engine, costs, identity):
    trades = r.add_signal_dates(r.closed_episode_rows(result.fills,result.corporate_actions),result.orders,result.fills)
    frames = {k:pd.DataFrame([asdict(x) for x in v]) for k,v in [('fills',result.fills),('orders',result.orders)]}
    frames.update(trades=pd.DataFrame(trades), equity=result.equity_curve,
                  exposures=pd.DataFrame(provider.exposures), attempts=pd.DataFrame(engine.attempts),
                  corporate_actions=pd.DataFrame([asdict(x) for x in result.corporate_actions],
                      columns=['ts_code','effective_date','cash_amount','stock_shares']))
    for key,frame in frames.items():
        frame.to_csv(folder/(key+'.csv'),index=False)
    dates = {o.order_id:o.signal_date for o in result.orders}
    audit = dict(next_open=all(f.trade_date>dates[r.original_order_id(f.order_id)] for f in result.fills),
                 min_cash=float(result.equity_curve.cash.min()),
                 buy_lots=all(f.quantity%costs.lot_size==0 for f in result.fills if f.side==r.OrderSide.BUY),
                 rejections=result.reject_counts,costs=costs.to_dict())
    if not audit['next_open'] or not audit['buy_lots'] or audit['min_cash'] < -1e-6:
        raise ValueError('D56 execution invariant')
    r._write_json(folder/'audit.json',audit)
    r._write_json(folder/'complete.json',dict(identity=identity,
        hashes={p.name:r._sha256(p) for p in folder.iterdir() if p.is_file() and p.name!='complete.json'}))


def run_omission(version,prepared,identity):
    name = f'{version}_miss_winner_slip10'
    folder = OUTPUT/name
    if folder.exists() and (folder/'complete.json').exists():
        from core.quant.research.strategy_one_d44 import verify_completed
        if verify_completed(folder,identity):
            return
    if folder.exists() and any(folder.iterdir()):
        raise ValueError('preserve incomplete diagnostic before repair: '+name)
    folder.mkdir(exist_ok=True)
    costs = replace(r.CostModel.load_defaults(),slippage_rate=.001)
    if version == 'D23':
        provider,_ = original_provider(prepared,'baseline',costs)
        engine = BudgetAuditEngine(prepared[1],1e6,costs,valuation_field='close',corporate_actions=prepared[5],cancelled=set())
    else:
        provider,_ = ma_provider(prepared,'ma_cross',costs)
        engine = ScalingEngine(prepared[1],1e6,costs,valuation_field='close',corporate_actions=prepared[5],cancelled=set(),observer=provider)
    code,signal = winner_entry(read_csv(REFERENCES[f'{version}_slip10']/'trades.csv'))
    r._write_json(folder/'omitted.json',dict(ts_code=code,signal_date=signal,
        selection='largest already-observed closed net-profit event; sensitivity only, not tradable selection'))
    r._reset_order_counter()
    print('[D56] actual replay',name,code,signal,flush=True)
    result = engine.run(SkipEntry(provider,code,signal))
    if any(o.ts_code==code and o.signal_date==signal and o.side==r.OrderSide.BUY and o.reason=='entry' for o in result.orders):
        raise ValueError('winner entry was not omitted')
    _save_result(folder,result,provider,engine,costs,identity)


def summarize(benchmark):
    rows,concentration,curves = [],[],{}
    for name in [*REFERENCES,*NEW_ACCOUNTS]:
        path = account_path(name)
        curve,exp,trades = (read_csv(path/(f+'.csv')) for f in ('equity','exposures','trades'))
        align_exposures(curve,exp)
        bp = int(name.rsplit('slip',1)[1])
        for period,lo,hi in [('background',2016,2026),*PERIODS]:
            keep = pd.to_datetime(exp.trade_date).dt.year.between(lo,hi)
            closed = trades.loc[pd.to_datetime(trades.exit_date).dt.year.between(lo,hi)]
            row = dict(candidate_id=name,slippage_bp=bp,period=period,
                       **summarize_curve(curve,lo,hi),average_exposure=float(exp.loc[keep,'exposure'].mean()),
                       closed_trades=len(closed),win_rate=float(closed.net_pnl.gt(0).mean()),
                       mean_event_return_pct=float(closed.return_pct.mean()))
            rows.append(row)
            concentration.append(dict(candidate_id=name,period=period,**winner_dependence(closed)))
        curves[name]=curve
        if name in REFERENCES:
            diagnostic = index_diagnostic(curve,exp,benchmark)
            diagnostic.to_csv(OUTPUT/(name+'_index_diagnostic.csv'),index=False)
            for period,lo,hi in [('background',2016,2026),*PERIODS]:
                rows.append(dict(candidate_id=name+'_lagged_exposure_index',slippage_bp=0,period=period,
                    **summarize_curve(diagnostic,lo,hi),diagnostic_not_executable=True))
    dates = pd.DatetimeIndex(next(iter(curves.values())).trade_date)
    price = benchmark_levels(dates,benchmark)
    for label,values in [('cash',pd.Series(1e6,index=dates)),('CSI300_price',price/price.iloc[0]*1e6)]:
        curve = pd.DataFrame(dict(trade_date=dates,equity=values.to_numpy()))
        curve.to_csv(OUTPUT/(label+'.csv'),index=False)
        for period,lo,hi in [('background',2016,2026),*PERIODS]:
            rows.append(dict(candidate_id=label,slippage_bp=0,period=period,
                **summarize_curve(curve,lo,hi),diagnostic_not_executable=True))
    pd.DataFrame(rows).to_csv(OUTPUT/'comparison.csv',index=False)
    pd.DataFrame(concentration).to_csv(OUTPUT/'winner_dependence.csv',index=False)
    intervals=[]
    for bp in (10,20):
        a,b = f'MA5_20_slip{bp}',f'match_ma_cross_slip{bp}'
        delta=r.paired_log_returns(curves[a],curves[b])
        for period,lo,hi in PERIODS:
            part=delta.loc[delta.index.year.to_series(index=delta.index).between(lo,hi)]
            intervals.append(dict(candidate_id=a,reference=b,period=period,
                **r.calendar_bootstrap(part,part.index,block_length=60,samples=1000,seed=7)))
    for row,p in zip(intervals,r.holm_adjust([x['p_centered'] for x in intervals])):
        row['holm_p']=p
    pd.DataFrame(intervals).to_csv(OUTPUT/'intervals.csv',index=False)


def run():
    started=time.perf_counter()
    OUTPUT.mkdir(parents=True,exist_ok=True)
    proofs=verify_archive(D51)
    registry=read_json(D51/'trial_registry.json')
    dependencies=registry['dependencies']
    for name,digest in dependencies.items():
        if r._sha256(Path(name))!=digest:
            raise ValueError('frozen dependency drift: '+name)
    source_files=[D51/'manifest.json',SPEC,Path(__file__),Path(__file__).with_name('final_validation.py')]
    for path in REFERENCES.values():
        source_files.extend(path/name for name in ('equity.csv','exposures.csv','orders.csv','fills.csv','trades.csv','audit.json','corporate_actions.csv'))
    frozen=dict(source_hashes={str(p):r._sha256(p) for p in source_files},dependencies=dependencies,
                references={k:str(v) for k,v in REFERENCES.items()},new_accounts=list(NEW_ACCOUNTS),
                version_names=['D23','MA5_20'],source_archive_verification=proofs)
    identity=hashlib.sha256(json.dumps(frozen,sort_keys=True).encode()).hexdigest()
    frozen['identity']=identity
    target=OUTPUT/'run_identity.json'
    if target.exists() and read_json(target)!=frozen:
        raise ValueError('D56 audit identity drift; repair must preserve prior round evidence')
    if not target.exists():
        r._write_json(target,frozen)
    training=[];weights={}
    for bp in (10,20):
        table=annual_weights(read_csv(REFERENCES[f'MA5_20_slip{bp}']/'exposures.csv'),
                             read_csv(REFERENCES[f'D23_slip{bp}']/'exposures.csv'),range(2021,2027))
        table['slippage_bp']=bp
        training.append(table)
        weights[bp]={'match_ma_cross':dict(zip(table.year.astype(int),table.weight.astype(float)))}
    pd.concat(training,ignore_index=True).to_csv(OUTPUT/'annual_weights.csv',index=False)
    print('[D56] frozen; preparing existing strategy inputs',flush=True)
    prepared=list(r._prepare(r.QuantSettings.from_env()))
    prepared[1]['ind_ma']=prepared[1].ma_cross
    benchmark=load_benchmark()
    benchmark.rename('close').rename_axis('trade_date').to_csv(OUTPUT/'benchmark_input.csv')
    r._write_json(OUTPUT/'data_identity.json',prepared[-1])
    # Reuse D49's existing causal yearly-target sizing and actual broker engine.
    d49.OUTPUT=OUTPUT
    for bp in (10,20):
        d49.run_account('match_ma_cross',bp,prepared,weights[bp],identity)
        r._write_json(OUTPUT/'run_status.json',dict(status='running',last_completed=f'match_ma_cross_slip{bp}',seconds=time.perf_counter()-started))
    for version in ('D23','MA5_20'):
        run_omission(version,prepared,identity)
        r._write_json(OUTPUT/'run_status.json',dict(status='running',last_completed=version+'_miss_winner_slip10',seconds=time.perf_counter()-started))
    summarize(benchmark)
    r._write_json(OUTPUT/'run_status.json',dict(status='first_round_accounts_complete',identity=identity,
        candidates=2,new_diagnostic_accounts=4,seconds=time.perf_counter()-started,
        historical_not_out_of_sample=True,production_changed=False))
    print('[D56] first-round replays complete',time.perf_counter()-started,flush=True)


def load_benchmark():
    from core.quant.data.repository import QuantRepository
    repo=QuantRepository(r.QuantSettings.from_env().db_path,read_only=True)
    try:
        frame=repo.connection.execute("SELECT trade_date,close FROM raw_index_daily WHERE ts_code='000300.SH' "
            "AND trade_date BETWEEN '2015-12-01' AND '2026-08-27' ORDER BY trade_date").df()
        return pd.Series(frame.close.to_numpy(),index=pd.DatetimeIndex(frame.trade_date))
    finally:
        repo.close()


if __name__=='__main__':
    import argparse
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--summarize-only',action='store_true')
    parser.add_argument('--output',type=Path)
    args=parser.parse_args()
    if args.output:
        OUTPUT=args.output
    if args.summarize_only:
        old=read_json(OUTPUT/'run_identity.json')
        repair=dict(reason='initial NAV seed lacks exposure; index needs pre-session close; no order/fill changes',
            first_round_identity=old['identity'],old_code_hashes={k:v for k,v in old['source_hashes'].items() if k.endswith('.py')},
            corrected_code_hashes={str(p):r._sha256(p) for p in [Path(__file__),Path(__file__).with_name('final_validation.py')]},
            account_hashes={name:r._sha256(OUTPUT/name/'complete.json') for name in NEW_ACCOUNTS})
        audit_number=len(list(OUTPUT.glob('round2_summary_repair*.json')))+1
        r._write_json(OUTPUT/f'round2_summary_repair_{audit_number:02d}.json',repair)
        benchmark=load_benchmark()
        benchmark.rename('close').rename_axis('trade_date').to_csv(OUTPUT/'benchmark_input.csv')
        summarize(benchmark)
        r._write_json(OUTPUT/'run_status.json',dict(status='second_round_summary_complete',identity=old['identity'],
            diagnostic_accounts_reused_without_mutation=True,production_changed=False))
        print('[D56] corrected summary complete; no trading policy or fill changed',flush=True)
    else:
        run()
