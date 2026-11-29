"""Eight preregistered D48 execution-budget accounts; no production changes."""
from dataclasses import asdict, replace
from pathlib import Path
import hashlib
import json
import time
import numpy as np
import pandas as pd
from core.quant.research import strategy_one_d33_rank as r
from core.quant.research.execution_budget import MODES, ExecutionBudget, BudgetAuditEngine
from core.quant.research.strategy_one_d44 import verify_completed, PERIODS, OUTPUT as D44

OUTPUT = Path('research/backtests/2026-10-18-d48-execution-budget')
CODE = ['execution_budget.py', 'strategy_one_d48.py']


def build_provider(prepared, mode, costs):
    spec, bars, ranked, _, strong, *_ = prepared
    frame = ranked.loc[ranked.entry_hit, ['ts_code', 'trade_date', 'entry_hit', 'rank_score']].rename(
        columns={'entry_hit': r.HIT_COLUMN, 'rank_score': r.SCORE_COLUMN})
    rules = r._StrategyOneExitRules(spec, frame, bars, params=r.FIXED_EXIT_PARAMS)
    raw = r._SignalExecutor(spec, frame, rules, costs)
    if mode == 'weight9':
        raw._target_weight = .09
    provider = r.RecentCohortPositionCap(r.RegimePositionCap(raw, strong), rule='any_loss')
    return ExecutionBudget(provider, mode, costs), len(frame)


def run_account(mode, bp, prepared, identity):
    name = f'{mode}_slip{bp}'
    folder = OUTPUT/name; folder.mkdir(exist_ok=True)
    if verify_completed(folder, identity):
        print('[D48] verified cache', name, flush=True)
        return json.loads((folder/'metrics.json').read_text(encoding='utf-8'))
    costs = replace(r.CostModel.load_defaults(), slippage_rate=bp/10000)
    provider, signals = build_provider(prepared, mode, costs)
    engine = BudgetAuditEngine(prepared[1], 1e6, costs, valuation_field='close', corporate_actions=prepared[5], cancelled=set())
    r._reset_order_counter(); print('[D48] running', name, flush=True)
    result = engine.run(provider)
    trades = r.add_signal_dates(r.closed_episode_rows(result.fills, result.corporate_actions), result.orders, result.fills)
    metrics = dict(candidate_id=name, policy=mode, slippage_bp=bp,
        **r.event_metrics(trades, signal_count=signals, buy_event_count=sum(f.side == r.OrderSide.BUY for f in result.fills)))
    metrics.update(r.compute_metrics(result.equity_curve, result.fills, decisions=result.decisions,
        benchmark=prepared[6], corporate_actions=result.corporate_actions))
    for period, (lo, hi) in r.SEGMENTS.items():
        metrics.update({period+'_'+k: v for k, v in r.portfolio_segment_metrics(result.equity_curve, lo, hi).items()})
    frames = {key: pd.DataFrame([asdict(x) for x in values]) for key, values in
        [('fills', result.fills), ('orders', result.orders)]}
    frames.update(trades=pd.DataFrame(trades), equity=result.equity_curve,
        source_orders=pd.DataFrame(provider.source_orders), requests=pd.DataFrame(provider.requests),
        batches=pd.DataFrame(provider.batches), exposures=pd.DataFrame(provider.exposures), attempts=pd.DataFrame(engine.attempts),
        corporate_actions=pd.DataFrame([asdict(x) for x in result.corporate_actions],
            columns=['ts_code', 'effective_date', 'cash_amount', 'stock_shares']))
    for filename, frame in frames.items():
        frame.to_csv(folder/(filename+'.csv'), index=False)
    buys = frames['attempts'].loc[frames['attempts'].side.eq('buy')]
    requests, batches = frames['requests'], frames['batches']
    metrics.update(cash_rejections=int(buys.reject_reason.eq('insufficient_cash').sum()),
        buy_attempts=len(buys), buy_fills=int(buys.filled_quantity.gt(0).sum()),
        cash_rejection_rate=float(buys.reject_reason.eq('insufficient_cash').mean()),
        adjusted_orders=int(requests.quantity.lt(requests.original_quantity).sum()),
        zero_lot_orders=int(requests.quantity.eq(0).sum()),
        overbudget_batches=int(batches.original_reserve.gt(batches.cash+1e-6).sum()),
        average_exposure=float(frames['exposures'].exposure.mean()),
        min_cash=float(result.equity_curve.cash.min()))
    signal_dates = {o.order_id: o.signal_date for o in result.orders}
    audit = dict(next_open=all(f.trade_date > signal_dates[r.original_order_id(f.order_id)] for f in result.fills),
        buy_lots=all(f.quantity % costs.lot_size == 0 for f in result.fills if f.side == r.OrderSide.BUY),
        min_cash=metrics['min_cash'], rejections=result.reject_counts, costs=costs.to_dict(),
        cost_repairs=engine.cost_repairs, baseline_parity=None)
    if not audit['next_open'] or audit['min_cash'] < -1e-6:
        raise ValueError('D48 execution constraints failed')
    if mode == 'baseline':
        old = D44/('d23_baseline'+('_slip20' if bp == 20 else ''))
        for key in ['equity', 'fills']:
            actual = pd.read_csv(folder/(key+'.csv'))
            pd.testing.assert_frame_equal(actual, pd.read_csv(old/(key+'.csv')), check_dtype=False, rtol=0, atol=1e-7)
        audit['baseline_parity'] = 'all equity and fills match D44 within 1e-7'
    r._write_json(folder/'audit.json', audit); r._write_json(folder/'metrics.json', metrics)
    if not r.execution_check(folder, metrics['closed_event_count']):
        raise ValueError('D48 standard execution check failed')
    r._write_json(folder/'complete.json', dict(identity=identity,
        hashes={p.name: r._sha256(p) for p in folder.iterdir() if p.is_file() and p.name != 'complete.json'}))
    print(f"[D48] {name}: cash rejects={metrics['cash_rejections']} CAGR={metrics['annualized_return']:.5f} DD={metrics['max_drawdown']:.5f}", flush=True)
    return metrics


def analyze(rows, calendar):
    summary = pd.DataFrame(rows); summary.to_csv(OUTPUT/'comparison.csv', index=False)
    indexed = summary.set_index('candidate_id')
    curves = {n: pd.read_csv(OUTPUT/n/'equity.csv') for n in indexed.index}
    intervals, gates, paths, concentration, cases = [], {}, [], [], []
    for name in indexed.index:
        trades = pd.read_csv(OUTPUT/name/'trades.csv')
        wins = trades.loc[trades.net_pnl.gt(0)].nlargest(5, 'net_pnl')
        all_profit = trades.loc[trades.net_pnl.gt(0), 'net_pnl'].sum()
        total = trades.net_pnl.sum()
        concentration.append(dict(candidate_id=name, closed_pnl=total, positive_pnl=all_profit,
            biggest_pnl=wins.net_pnl.iloc[0], top5_pnl=wins.net_pnl.sum(),
            biggest_share_positive=wins.net_pnl.iloc[0]/all_profit, top5_share_positive=wins.net_pnl.sum()/all_profit,
            biggest_share_net=wins.net_pnl.iloc[0]/total))
        for row in wins.itertuples():
            cases.append(dict(candidate_id=name, ts_code=row.ts_code, entry_date=row.entry_date,
                exit_date=row.exit_date, return_pct=row.return_pct, net_pnl=row.net_pnl))
    pd.DataFrame(concentration).to_csv(OUTPUT/'winner_concentration.csv', index=False)
    pd.DataFrame(cases).to_csv(OUTPUT/'winner_cases.csv', index=False)
    for mode in MODES:
        for cost in [10, 20]:
            if mode == 'baseline':
                continue
            name, ref = f'{mode}_slip{cost}', f'baseline_slip{cost}'
            delta = r.paired_log_returns(curves[name], curves[ref])
            for period, lo, hi in PERIODS:
                dates = pd.DatetimeIndex([d for d in calendar if lo <= d.year <= hi])
                part = delta.loc[(delta.index.year >= lo) & (delta.index.year <= hi)]
                intervals.append(dict(candidate_id=name, reference=ref, period=period,
                    **r.calendar_bootstrap(part, dates, block_length=60, samples=1000, seed=7)))
        low, high = indexed.loc[f'{mode}_slip10'], indexed.loc[f'{mode}_slip20']
        base_low, base_high = indexed.loc['baseline_slip10'], indexed.loc['baseline_slip20']
        sensitivity = abs(high.annualized_return-low.annualized_return)
        if mode in ['priority', 'proportional']:
            checks = dict(cost_sensitivity_at_most2pp=sensitivity <= .02,
                cost_sensitivity_no_worse=sensitivity <= abs(base_high.annualized_return-base_low.annualized_return))
            for cost in [10, 20]:
                row, base, control = (indexed.loc[f'{m}_slip{cost}'] for m in [mode, 'baseline', 'weight9'])
                checks.update({f'slip{cost}_'+k: bool(v) for k, v in dict(
                    cash_rejects_halved=row.cash_rejections <= base.cash_rejections*.5,
                    return_within1pp=row.annualized_return >= base.annualized_return-.01,
                    dd_within05pp=row.max_drawdown <= base.max_drawdown+.005,
                    calmar_at_least_weight9=row.calmar >= control.calmar,
                    return_within1pp_weight9=row.annualized_return >= control.annualized_return-.01).items()})
                for segment in ['confirmation', 'final']:
                    field = segment+'_portfolio_'
                    checks[f'slip{cost}_{segment}_return_within1pp'] = row[field+'annualized_return'] >= base[field+'annualized_return']-.01
                    checks[f'slip{cost}_{segment}_dd_within05pp'] = row[field+'max_drawdown'] <= base[field+'max_drawdown']+.005
            gates[mode] = dict(observation_candidate=bool(all(checks.values())), checks={k: bool(v) for k,v in checks.items()}, formal_upgrade=False)
        # Both entries still open at cutoff count in set comparisons, not just closed trades.
        for cost_a, mode_a, cost_b, mode_b, family in [(10, mode, 20, mode, 'cost'),
                *([] if mode == 'baseline' else [(10, 'baseline', 10, mode, 'policy'), (20, 'baseline', 20, mode, 'policy')])]:
            a, b = f'{mode_a}_slip{cost_a}', f'{mode_b}_slip{cost_b}'
            fa, fb = (pd.read_csv(OUTPUT/n/'fills.csv') for n in [a,b])
            ea, eb = (set(zip(f.loc[f.side.eq('buy')].ts_code, f.loc[f.side.eq('buy')].trade_date)) for f in [fa,fb])
            paths.append(dict(reference=a, candidate=b, family=family, common=len(ea&eb), reference_only=len(ea-eb), candidate_only=len(eb-ea),
                sensitivity_cagr_pp=100*(indexed.loc[b].annualized_return-indexed.loc[a].annualized_return)))
            changes = [dict(ts_code=c, entry_date=d, side=side) for side, keys in [('reference_only',ea-eb), ('candidate_only',eb-ea)] for c,d in sorted(keys)]
            pd.DataFrame(changes, columns=['ts_code', 'entry_date', 'side']).to_csv(OUTPUT/f'{a}_vs_{b}_entries.csv', index=False)
    for item, p in zip(intervals, r.holm_adjust([x['p_centered'] for x in intervals])):
        item['holm_p'] = p
    pd.DataFrame(paths).to_csv(OUTPUT/'entry_path_changes.csv', index=False)
    pd.DataFrame(intervals).to_csv(OUTPUT/'intervals.csv', index=False)
    r._write_json(OUTPUT/'observation_gates.json', gates)


def run():
    started = time.perf_counter(); OUTPUT.mkdir(exist_ok=True, parents=True)
    prepared = r._prepare(r.QuantSettings.from_env())
    sources = {str(p): r._sha256(p) for p in [D44/'manifest.json',
        *[D44/name/file for name in ['d23_baseline', 'd23_baseline_slip20'] for file in ['fills.csv', 'equity.csv']]]}
    dependency_registry = json.loads(Path('research/backtests/2026-10-17-d46-budgeted-add/trial_registry.json').read_text(encoding='utf-8'))
    dependencies = {name: r._sha256(Path(name)) for name in dependency_registry['dependencies']}
    if dependencies != dependency_registry['dependencies']:
        raise ValueError('frozen dependency drift')
    identity_data = dict(spec=r._sha256(OUTPUT/'SPEC.md'), metadata=prepared[-1], sources=sources, dependencies=dependencies,
        code={str(Path(__file__).with_name(n)): r._sha256(Path(__file__).with_name(n)) for n in CODE})
    identity = hashlib.sha256(json.dumps(identity_data, sort_keys=True).encode()).hexdigest()
    r._write_json(OUTPUT/'trial_registry.json', dict(identity=identity, **identity_data,
        trials=[f'{m}_slip{bp}' for bp in [10,20] for m in MODES], production='unchanged D23'))
    rows = []
    for bp in [10,20]:
        for mode in MODES:
            rows.append(run_account(mode, bp, prepared, identity))
            r._write_json(OUTPUT/'run_status.json', dict(status='running', completed=[x['candidate_id'] for x in rows], seconds=time.perf_counter()-started))
    codes = set()
    for row in rows:
        codes.update(pd.read_csv(OUTPUT/row['candidate_id']/'source_orders.csv').ts_code)
    prepared[1].loc[prepared[1].ts_code.isin(codes), ['ts_code','trade_date','open','close']].to_parquet(OUTPUT/'audit_quotes.parquet', index=False)
    analyze(rows, prepared[7])
    r._write_json(OUTPUT/'run_status.json', dict(status='accounts_complete', identity=identity,
        completed=[x['candidate_id'] for x in rows], seconds=time.perf_counter()-started))
    print('[D48] all eight accounts complete', time.perf_counter()-started, flush=True)


if __name__ == '__main__':
    run()
