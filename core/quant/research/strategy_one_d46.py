"""Ten preregistered D46 accounts, shared data load and budget-matched contrasts."""
from dataclasses import asdict
from datetime import date
from pathlib import Path
import hashlib
import json
import time
import numpy as np
import pandas as pd
from core.quant.research import strategy_one_d33_rank as r
from core.quant.research.budgeted_add import MODES, AnchoredExitRules, BudgetedAddExecutor
from core.quant.research.startup_risk_policy import RiskPolicyEngine
from core.quant.research.strategy_one_d44 import verify_completed, PERIODS, OUTPUT as D44
from core.quant.data.repository import QuantRepository

OUTPUT = Path('research/backtests/2026-10-17-d46-budgeted-add')
CODE = ['budgeted_add.py', 'strategy_one_d46.py']


def run_account(scope, mode, prepared, identity):
    name = scope+'_'+mode
    folder = OUTPUT/name; folder.mkdir(exist_ok=True)
    if verify_completed(folder, identity):
        print('[D46] verified cache', name, flush=True)
        return json.loads((folder/'metrics.json').read_text(encoding='utf-8'))
    spec, bars, ranked, _, strong, actions, benchmark, calendar, _ = prepared
    selected = r.select_top3(ranked, ranked.rank_score.to_numpy()) if scope == 'top3' else ranked
    frame = selected.loc[selected.entry_hit, ['ts_code', 'trade_date', 'entry_hit', 'rank_score']].rename(
        columns={'entry_hit': r.HIT_COLUMN, 'rank_score': r.SCORE_COLUMN})
    states = {}; costs = r.CostModel.load_defaults()
    rules = AnchoredExitRules(spec, frame, bars, params=r.FIXED_EXIT_PARAMS, states=states)
    raw = r._SignalExecutor(spec, frame, rules, costs)
    provider = r.RecentCohortPositionCap(r.RegimePositionCap(raw, strong), rule='any_loss')
    overlay = BudgetedAddExecutor(provider, raw=raw, states=states, mode=mode, strong_dates=strong, costs=costs)
    engine = RiskPolicyEngine(bars, 1e6, costs, valuation_field='close', corporate_actions=actions, cancelled=set())
    r._reset_order_counter(); print('[D46] running', name, flush=True)
    result = engine.run(overlay)
    trades = r.add_signal_dates(r.closed_episode_rows(result.fills, result.corporate_actions), result.orders, result.fills)
    fills = pd.DataFrame([asdict(x) for x in result.fills])
    adds = fills.loc[fills.reason.str.startswith('d46_add_')].copy()
    initial = fills.loc[fills.reason.eq('entry')]
    metrics = dict(candidate_id=name, scope=scope, policy=mode,
        **r.event_metrics(trades, signal_count=len(frame), buy_event_count=sum(f.side == r.OrderSide.BUY for f in result.fills)))
    metrics.update(r.compute_metrics(result.equity_curve, result.fills, decisions=result.decisions,
        benchmark=benchmark, corporate_actions=result.corporate_actions))
    metrics.update(add_requests=len(overlay.requests), actual_added_episodes=len(adds),
        add_quantity=int(adds.quantity.sum()), initial_buy_notional=float((initial.quantity*initial.price).sum()),
        add_buy_notional=float((adds.quantity*adds.price).sum()))
    for period, (lo, hi) in r.SEGMENTS.items():
        metrics.update({period+'_'+k: v for k, v in r.portfolio_segment_metrics(result.equity_curve, lo, hi).items()})
    fills.to_csv(folder/'fills.csv', index=False)
    pd.DataFrame([asdict(x) for x in result.orders]).to_csv(folder/'orders.csv', index=False)
    pd.DataFrame([asdict(x) for x in result.corporate_actions], columns=['ts_code', 'effective_date', 'cash_amount', 'stock_shares']).to_csv(folder/'corporate_actions.csv', index=False)
    pd.DataFrame([asdict(x) for x in result.decisions]).to_csv(folder/'decisions.csv', index=False)
    pd.DataFrame(trades).to_csv(folder/'trades.csv', index=False)
    result.equity_curve.to_csv(folder/'equity.csv', index=False)
    pd.DataFrame(overlay.samples).to_parquet(folder/'samples.parquet', index=False)
    requests = pd.DataFrame(overlay.requests, columns=list(dict.fromkeys([
        'ts_code', 'entry_date', 'trade_date', 'order_id', 'quantity', *pd.DataFrame(overlay.samples).columns])))
    requests.to_csv(folder/'requests.csv', index=False)
    pd.DataFrame(overlay.initial_orders).to_csv(folder/'initial_orders.csv', index=False)
    exposures = pd.DataFrame(overlay.exposures)
    exposures.to_csv(folder/'exposures.csv', index=False)
    samples = pd.DataFrame(overlay.samples)
    metrics.update(market_value_days=float(exposures.market_value.sum()), cost_value_days=float(exposures.cost_value.sum()),
        average_exposure=float(exposures.exposure.mean()),
        exposure_above10pct_states=int(samples.actual_exposure.gt(.100001).sum()))
    dates = {o.order_id: o.signal_date for o in result.orders}
    audit = dict(next_open=all(f.trade_date > dates[r.original_order_id(f.order_id)] for f in result.fills),
        buy_lots=all(f.quantity % costs.lot_size == 0 for f in result.fills if f.side == r.OrderSide.BUY),
        min_cash=float(result.equity_curve.cash.min()), rejections=result.reject_counts, costs=costs.to_dict(),
        add_requests=len(overlay.requests), actual_added_episodes=len(adds), cost_repairs=engine.cost_repairs,
        one_add_per_episode=not requests.duplicated(['ts_code', 'entry_date']).any(), baseline_parity=None)
    if not audit['next_open'] or audit['min_cash'] < -1e-6 or not audit['one_add_per_episode']:
        raise ValueError('D46 execution audit failed')
    if mode == 'full10':
        old = D44/(scope+'_baseline')
        pd.testing.assert_frame_equal(result.equity_curve.astype({'trade_date': str}), pd.read_csv(old/'equity.csv'),
            check_dtype=False, rtol=0, atol=1e-7)
        pd.testing.assert_frame_equal(fills.astype({'trade_date': str, 'side': str}), pd.read_csv(old/'fills.csv'),
            check_dtype=False, rtol=0, atol=1e-7)
        audit['baseline_parity'] = 'all daily equity and fills exact within 1e-7'
    r._write_json(folder/'audit.json', audit); r._write_json(folder/'metrics.json', metrics)
    if not r.execution_check(folder, metrics['closed_event_count']):
        raise ValueError('D46 standard execution check failed')
    r._write_json(folder/'complete.json', dict(identity=identity,
        hashes={p.name: r._sha256(p) for p in folder.iterdir() if p.is_file() and p.name != 'complete.json'}))
    print(f"[D46] {name} CAGR={metrics['annualized_return']:.5f} DD={metrics['max_drawdown']:.5f} added={len(adds)}/{len(requests)}", flush=True)
    return metrics


def analyze(rows, calendar):
    summary = pd.DataFrame(rows); summary.to_csv(OUTPUT/'comparison.csv', index=False)
    table = summary.set_index('candidate_id')
    curves = {name: pd.read_csv(OUTPUT/name/'equity.csv') for name in table.index}
    intervals, cases, coverage, gates = [], [], [], {}
    for scope in ['d23', 'top3']:
        for baseline, candidates, family in [('half_none', MODES[2:], 'add_vs_none'),
                ('half_fixed5', MODES[3:], 'confirmation_vs_time')]:
            for mode in candidates:
                name, ref = scope+'_'+mode, scope+'_'+baseline
                delta = r.paired_log_returns(curves[name], curves[ref])
                for period, lo, hi in PERIODS:
                    dates = pd.DatetimeIndex([d for d in calendar if lo <= d.year <= hi])
                    part = delta.loc[(delta.index.year >= lo) & (delta.index.year <= hi)]
                    intervals.append(dict(candidate_id=name, reference=ref, family=family, period=period,
                        **r.calendar_bootstrap(part, dates, block_length=60, samples=1000, seed=7)))
        base = pd.read_csv(OUTPUT/(scope+'_half_none')/'trades.csv')
        for mode in MODES[2:]:
            name = scope+'_'+mode; row = table.loc[name]; timed = table.loc[scope+'_half_fixed5']
            if mode != 'half_fixed5':
                checks = dict(full_return_higher=row.annualized_return > timed.annualized_return,
                    drawdown_not_worse=row.max_drawdown <= timed.max_drawdown,
                    at_least50_actual_adds=row.actual_added_episodes >= 50)
                for segment in ['confirmation', 'final']:
                    field = segment+'_portfolio_annualized_return'
                    checks[segment+'_return_not_worse'] = row[field] >= timed[field]
                gates[name] = dict(observation_candidate=bool(all(checks.values())), checks=checks, formal_upgrade=False)
            folder = OUTPUT/name
            actual = pd.read_csv(folder/'trades.csv')
            requests = pd.read_csv(folder/'requests.csv')
            fills = pd.read_csv(folder/'fills.csv')
            adds = fills.loc[fills.reason.str.startswith('d46_add_')].merge(
                requests[['order_id', 'entry_date', 'quantity']], on='order_id', suffixes=('_filled', '_requested'), validate='one_to_one')
            adds['notional'] = adds.quantity_filled*adds.price
            adds['buy_cost'] = adds.notional+adds.commission+adds.transfer_fee
            adds.to_csv(folder/'add_fills.csv', index=False)
            joined = actual.merge(base, on=['ts_code', 'entry_date'], suffixes=('_candidate', '_none'), validate='one_to_one')
            joined['delta_pnl'] = joined.net_pnl_candidate-joined.net_pnl_none
            joined['delta_return_pct'] = joined.return_pct_candidate-joined.return_pct_none
            joined = joined.merge(adds[['ts_code', 'entry_date', 'buy_cost']], on=['ts_code', 'entry_date'], how='left', validate='one_to_one')
            joined.to_csv(folder/'matched_episodes.csv', index=False)
            added = joined.loc[joined.buy_cost.notna()]
            coverage.append(dict(candidate_id=name, candidate_episodes=len(actual), common_initial_entries=len(joined),
                none_only_entries=len(base)-len(joined), candidate_only_entries=len(actual)-len(joined),
                actually_added_common_closed=len(added), matched_added_delta_pnl=added.delta_pnl.sum(),
                request_without_fill=len(requests)-len(adds), partial_adds=int(adds.quantity_filled.lt(adds.quantity_requested).sum())))
            for label, part in [('helped', added.nlargest(3, 'delta_pnl')), ('hurt', added.nsmallest(3, 'delta_pnl'))]:
                cases.extend(dict(candidate_id=name, case=label, ts_code=x.ts_code, entry_date=x.entry_date,
                    additional_buy_cost=x.buy_cost, delta_pnl=x.delta_pnl,
                    candidate_return_pct=x.return_pct_candidate, none_return_pct=x.return_pct_none) for x in part.itertuples())
            states = pd.read_parquet(folder/'samples.parquet')
            states.status.value_counts().rename_axis('status').reset_index(name='states').to_csv(folder/'block_counts.csv', index=False)
    for family in ['add_vs_none', 'confirmation_vs_time']:
        group = [x for x in intervals if x['family'] == family]
        for item, p in zip(group, r.holm_adjust([x['p_centered'] for x in group])):
            item['holm_p'] = p
    pd.DataFrame(intervals).to_csv(OUTPUT/'intervals.csv', index=False)
    pd.DataFrame(cases).to_csv(OUTPUT/'cases.csv', index=False)
    pd.DataFrame(coverage).to_csv(OUTPUT/'allocation_interference.csv', index=False)
    r._write_json(OUTPUT/'observation_gates.json', gates)
    return gates


def run():
    OUTPUT.mkdir(parents=True, exist_ok=True); started = time.perf_counter()
    prepared = r._prepare(r.QuantSettings.from_env())
    repo = QuantRepository(r.QuantSettings.from_env().db_path, read_only=True)
    try:
        available = [str(x) for x in repo.connection.execute('SELECT min(trade_date), max(trade_date) FROM raw_daily').fetchone()]
        if repo.data_version() != prepared[-1]['database_version']:
            raise ValueError('database changed during prepare')
    finally:
        repo.close()
    roots = ['contracts.py', 'service.py', 'analytics/metrics.py', 'engine/backtest.py', 'engine/portfolio.py',
        'engine/events.py', 'engine/costs.py', 'engine/corporate_actions.py', 'engine/constraints.py',
        'research/strategy_one_d19.py', 'research/strategy_one_d21.py', 'research/strategy_one_d23.py',
        'research/strategy_one_optimization.py', 'research/strategy_one_d31.py', 'research/strategy_one_d31_rules.py',
        'research/strategy_one_d33_rank.py', 'research/strategy_one_d32.py', 'research/matrix.py',
        'research/reversal_matrix.py', 'research/calendar_statistics.py', 'research/broad_review.py',
        'research/strategy_one_d44.py', 'research/startup_risk_policy.py', 'data/repository.py']
    dependencies = {str(Path('core/quant')/name): r._sha256(Path('core/quant')/name) for name in roots}
    dependencies['config/quant/defaults.json'] = r._sha256(Path('config/quant/defaults.json'))
    source = {str(p): r._sha256(p) for p in [D44/'manifest.json',
        D44/'d23_baseline/equity.csv', D44/'d23_baseline/fills.csv', D44/'top3_baseline/equity.csv', D44/'top3_baseline/fills.csv']}
    identity_data = dict(spec=r._sha256(OUTPUT/'SPEC.md'), code={n: r._sha256(Path(__file__).with_name(n)) for n in CODE},
        metadata=prepared[-1], source_hashes=source, dependencies=dependencies, available_window=available)
    identity = hashlib.sha256(json.dumps(identity_data, sort_keys=True).encode()).hexdigest()
    r._write_json(OUTPUT/'trial_registry.json', dict(identity=identity, **identity_data,
        core_trials=[scope+'_'+mode for scope in ['d23', 'top3'] for mode in MODES], formal_strategy='unchanged D23'))
    rows = []
    for scope in ['d23', 'top3']:
        for mode in MODES:
            rows.append(run_account(scope, mode, prepared, identity))
            r._write_json(OUTPUT/'run_status.json', dict(status='running', completed=[x['candidate_id'] for x in rows], seconds=time.perf_counter()-started))
    analyze(rows, prepared[7])
    r._write_json(OUTPUT/'run_status.json', dict(status='accounts_complete', identity=identity,
        completed=[x['candidate_id'] for x in rows], seconds=time.perf_counter()-started))
    print('[D46] accounts complete', time.perf_counter()-started, flush=True)


if __name__ == '__main__':
    run()
