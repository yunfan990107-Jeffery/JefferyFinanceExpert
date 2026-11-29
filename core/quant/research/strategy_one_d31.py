"""Run the preregistered D31 experiments; no production strategy is mutated."""
from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import asdict
from datetime import date
import gc
import json
from pathlib import Path
import time

import duckdb
import pandas as pd

from core.quant.analytics.metrics import compute_metrics
from core.quant.config import QuantSettings
from core.quant.contracts import OrderSide
from core.quant.data.repository import QuantRepository
from core.quant.engine.backtest import BacktestEngine
from core.quant.engine.corporate_actions import CorporateActionBook
from core.quant.engine.costs import CostModel
from core.quant.research.calendar_statistics import calendar_bootstrap
from core.quant.research.cash_breadth_reversal_backtest import HIT_COLUMN, SCORE_COLUMN, _json_safe
from core.quant.research.matrix import ENGINE_BAR_COLUMNS, _benchmark, closed_episode_rows, event_metrics
from core.quant.research.reversal_matrix import add_signal_dates, yearly_event_rows
from core.quant.research.strategy_one_d19 import FIXED_EXIT_PARAMS, RegimePositionCap, _prepare_candidates, apply_market_variant
from core.quant.research.strategy_one_d21 import _d21_warmup_start, apply_ranking_variant, build_rank_state, portfolio_segment_metrics
from core.quant.research.strategy_one_d23 import RecentCohortPositionCap, strategy_for_d23_variant
from core.quant.research.strategy_one_optimization import SEGMENTS, _StrategyOneExitRules, _segment_metrics
from core.quant.research.strategy_one_d31_rules import build_technical_state, rank_top_three, ResearchExitRules, ConfirmAddExecutor
from core.quant.research.strategy_one_unlimited import validate_frozen_inputs, _sha256
from core.quant.service import _SignalExecutor, _reset_order_counter

OUTPUT = Path('research/backtests/2026-10-09-d31-top3-add-exit')
FROZEN = Path('research/backtests/2026-09-30-strategy-one-tail-repair/replay/manifest.json')
RANKS = ('baseline', 'candle', 'compression', 'momentum')
ADDS = ('none', 'ma_cross', 'macd_cross', 'volume_breakout')
EXITS = ('hold10', 'hold30', 'hold40', 'trend_switch', 'atr_trail', 'channel')


def daily_win_difference(candidate: pd.DataFrame, baseline: pd.DataFrame) -> pd.Series:
    def rates(frame):
        return frame.assign(day=pd.to_datetime(frame.signal_date), win=frame.net_pnl.gt(0)).groupby('day').win.mean()
    a, b = rates(candidate), rates(baseline)
    return (a-b).dropna()


def assess_stage(rows: list[dict], baseline: dict, stage: str) -> dict:
    """Pick exactly once on discovery, then reject rather than reselect."""
    eligible = []
    for row in rows:
        if stage == 'rank':
            ok = (row['discovery_event_win_rate'] > baseline['discovery_event_win_rate']
                  and row['discovery_average_event_return'] >= baseline['discovery_average_event_return']
                  and row['discovery_event_profit_factor'] >= baseline['discovery_event_profit_factor']
                  and row['discovery_closed_event_count'] >= .8*baseline['discovery_closed_event_count'])
        else:
            ok = (row['discovery_portfolio_annualized_return'] > baseline['discovery_portfolio_annualized_return']
                  and row['discovery_portfolio_max_drawdown'] <= baseline['discovery_portfolio_max_drawdown'])
        if ok:
            eligible.append(row)
    if not eligible:
        return dict(selected=None, passed=False, gates={}, reason='no_discovery_candidate')
    key = 'discovery_event_win_rate' if stage == 'rank' else (
        'discovery_portfolio_annualized_return' if stage == 'add' else 'discovery_portfolio_sharpe')
    winner = sorted(eligible, key=lambda r: (-r[key], r['candidate_id']))[0]
    if stage == 'rank':
        gates = {
            'confirmation_win_plus3pp': winner['confirmation_event_win_rate'] >= baseline['confirmation_event_win_rate']+.03,
            'confirmation_mean_not_lower': winner['confirmation_average_event_return'] >= baseline['confirmation_average_event_return'],
            'confirmation_sample80pct': winner['confirmation_closed_event_count'] >= .8*baseline['confirmation_closed_event_count'],
            'final_win_not_lower': winner['final_event_win_rate'] >= baseline['final_event_win_rate'],
            'final_mean_not_lower': winner['final_average_event_return'] >= baseline['final_average_event_return'],
        }
    else:
        gates = {
            'full_return_higher': winner['annualized_return'] > baseline['annualized_return'],
            'full_drawdown_lower': winner['max_drawdown'] < baseline['max_drawdown'],
        }
        for segment in ('confirmation', 'final'):
            for metric, direction in [('portfolio_annualized_return', 'ge'), ('portfolio_max_drawdown', 'le')]:
                field = f'{segment}_{metric}'
                gates[field] = winner[field] >= baseline[field] if direction == 'ge' else winner[field] <= baseline[field]
        if stage == 'add':
            gates['at_least50_add_fills'] = winner['add_fill_count'] >= 50
    return dict(selected=winner['candidate_id'], passed=bool(all(gates.values())), gates=gates)


def _write_json(path, payload):
    def dates(value):
        if isinstance(value, date):
            return value.isoformat()
        raise TypeError(f'Unsupported audit value: {type(value)}')
    path.write_text(json.dumps(_json_safe(payload), ensure_ascii=False, indent=2, default=dates), encoding='utf-8')


def market_strong_dates(context, market):
    """Regime restrictions apply even on dates without any eligible stocks."""
    days = context.assign(raw_hit=True, cash_hit=True, technical_score=0.)
    classified = apply_market_variant(_prepare_candidates(days, market), 'union_low_mid_5slot')
    return set(classified.loc[classified.strong_only_day, 'trade_date'])


def _prepare(settings):
    manifest = json.loads(FROZEN.read_text(encoding='utf-8'))
    cache = validate_frozen_inputs(manifest, settings)
    start, end = (date.fromisoformat(manifest['period'][v]) for v in ('start', 'end'))
    repository = QuantRepository(settings.db_path, read_only=True)
    try:
        con = duckdb.connect()
        try:
            path = str(cache.relative_to(Path.cwd()))
            candidates = con.execute('SELECT * FROM read_parquet(?) WHERE raw_hit AND cash_hit', [path]).df()
            context = con.execute('SELECT trade_date, bool_or(breadth_rebound_hit) breadth_rebound_hit '
                                  'FROM read_parquet(?) GROUP BY trade_date', [path]).df()
        finally:
            con.close()
        market = repository.load_market_states(start, end, 'market.v1')
        gated = apply_market_variant(_prepare_candidates(candidates, market), 'union_low_mid_5slot')
        gated = gated.loc[gated.entry_hit].reset_index(drop=True)
        codes = sorted(gated.ts_code.unique())
        spec = strategy_for_d23_variant('recent_cohort_any_loss_cap5')
        warmup = _d21_warmup_start(repository, spec, start)
        print(f'[D31] loading {len(codes)} candidate symbols', flush=True)
        factors = repository.load_standard_bars(date(2015, 1, 1), end, codes)
        ranked = apply_ranking_variant(gated, build_rank_state(factors.loc[factors.trade_date.ge(warmup)],
                                       gated[['ts_code', 'trade_date']]), 'ma_depth_20')
        print(f'[D31] calculating causal state on {len(factors):,} observations', flush=True)
        state = build_technical_state(factors)
        bars = factors.loc[factors.trade_date.ge(start), ENGINE_BAR_COLUMNS].merge(
            state, on=['ts_code', 'trade_date'], how='left', validate='one_to_one')
        rank_state = state.merge(gated[['ts_code', 'trade_date']], on=['ts_code', 'trade_date'], validate='one_to_one')
        del factors, state
        gc.collect()
        calendar = repository.load_trade_dates(start, end)
        if sorted(bars.trade_date.unique()) != calendar:
            raise ValueError('candidate-only engine bars omit exchange sessions')
        metadata = dict(database_version=repository.data_version(), period=manifest['period'],
                        frozen_manifest_sha256=_sha256(FROZEN), candidate_cache_sha256=_sha256(cache),
                        candidate_days=len(gated), candidate_symbols=len(codes))
        return (spec, bars, ranked, rank_state, market_strong_dates(context, market),
                CorporateActionBook(repository.load_corporate_actions(start, end)),
                _benchmark(repository, start, end), calendar, metadata)
    finally:
        repository.close()


def run_study(output: Path = OUTPUT):
    output.mkdir(parents=True, exist_ok=True)
    started = time.perf_counter()
    spec, bars, ranked, state, strong, actions, benchmark, calendar, metadata = _prepare(QuantSettings.from_env())
    costs = CostModel.load_defaults()
    engine = BacktestEngine(bars, 1_000_000., costs, valuation_field='close', corporate_actions=actions)
    results, trades_by_id, yearly = [], {}, []

    def run_one(candidate_id, selected, *, mode='portfolio', add=None, exit_rule=None):
        print(f'[D31] running {candidate_id} ({time.perf_counter()-started:.0f}s)', flush=True)
        hit = selected.loc[selected.entry_hit].sort_values(['trade_date', 'ts_code'])
        frame = hit[['ts_code', 'trade_date', 'entry_hit', 'rank_score']].rename(
            columns={'entry_hit': HIT_COLUMN, 'rank_score': SCORE_COLUMN})
        states = {}
        rules = (_StrategyOneExitRules(spec, frame, bars, params=FIXED_EXIT_PARAMS)
                 if add is None and exit_rule is None else ResearchExitRules(states, exit_rule or 'hold20'))
        raw = _SignalExecutor(spec, frame, rules, costs, ignore_position_limit=mode == 'event',
                              fixed_entry_notional=100_000. if mode == 'event' else None)
        capped = raw if mode == 'event' else RecentCohortPositionCap(RegimePositionCap(raw, strong), rule='any_loss')
        provider = (ConfirmAddExecutor(capped, states=states, raw=raw, variant=add or 'none',
                                       strong_dates=strong, split=add is not None, lot_size=costs.lot_size)
                    if add is not None or exit_rule is not None else capped)
        engine.initial_capital = 1e12 if mode == 'event' else 1e6
        _reset_order_counter()
        result = engine.run(provider)
        trades = add_signal_dates(closed_episode_rows(result.fills, result.corporate_actions), result.orders, result.fills)
        metrics = event_metrics(trades, signal_count=len(hit), buy_event_count=sum(f.side == OrderSide.BUY for f in result.fills))
        metrics.update(candidate_id=candidate_id, mode=mode,
                       add_fill_count=sum(f.side == OrderSide.BUY and str(f.reason).startswith('add_') for f in result.fills))
        if mode == 'portfolio':
            metrics.update(compute_metrics(result.equity_curve, result.fills, decisions=result.decisions,
                                           benchmark=benchmark, corporate_actions=result.corporate_actions))
        for segment, (a,b) in SEGMENTS.items():
            metrics.update({f'{segment}_{k}':v for k,v in _segment_metrics(trades,a,b).items()})
            if mode == 'portfolio':
                metrics.update({f'{segment}_{k}':v for k,v in portfolio_segment_metrics(result.equity_curve,a,b).items()})
        folder = output / candidate_id
        folder.mkdir(exist_ok=True)
        trade_frame = pd.DataFrame(trades)
        trade_frame.to_csv(folder/'trades.csv', index=False)
        result.equity_curve.to_csv(folder/'equity.csv', index=False)
        pd.DataFrame([asdict(f) for f in result.fills]).to_csv(folder/'fills.csv', index=False)
        pd.DataFrame([asdict(o) for o in result.orders]).to_csv(folder/'orders.csv', index=False)
        positions = {c:asdict(p) for c,p in result.final_portfolio.positions.items() if p.total_shares>0}
        metrics['open_positions'] = len(positions)
        metrics['mean_daily_win_rate'] = float(trade_frame.assign(win=trade_frame.net_pnl.gt(0)).groupby('signal_date').win.mean().mean())
        audit = dict(rejections=result.reject_counts, open_positions=positions,
                     sell_reasons=dict(Counter(f.reason for f in result.fills if f.side == OrderSide.SELL)),
                     order_audit=provider.audit if isinstance(provider, ConfirmAddExecutor) else {},
                     all_buys_after_signal=all(f.trade_date>next(o.signal_date for o in result.orders if o.order_id==f.order_id)
                                               for f in result.fills if f.side == OrderSide.BUY))
        _write_json(folder/'audit.json', audit)
        _write_json(folder/'metrics.json', metrics)
        trades_by_id[candidate_id] = trade_frame
        results.append(metrics)
        yearly.extend(yearly_event_rows(candidate_id, trades))
        pd.DataFrame(results).to_csv(output/'comparison.csv', index=False)
        pd.DataFrame(yearly).to_csv(output/'yearly.csv', index=False)
        print(f'[D31] {candidate_id}: n={len(trades)}, win={metrics["event_win_rate"]:.3f}, '
              f'mean={metrics["average_event_return"]:.3f}%, CAGR={metrics.get("annualized_return",float("nan")):.3f}', flush=True)
        return metrics

    baseline = run_one('d23_baseline', ranked)
    expected = pd.read_csv(FROZEN.parent/'comparison.csv').set_index('candidate_id').loc['recent_cohort_any_loss_cap5']
    fields = ('annualized_return','max_drawdown','sharpe','closed_event_count','average_event_return','event_win_rate')
    parity = {k:abs(float(baseline[k])-float(expected[k]))<1e-8 for k in fields}
    _write_json(output/'baseline_parity.json', parity)
    if not all(parity.values()):
        raise ValueError(f'D23 baseline parity failed: {parity}')
    top_event, top_portfolio = [], {}
    for variant in RANKS:
        top = rank_top_three(ranked, state, variant)
        top.loc[top.entry_hit].to_csv(output/f'top3-{variant}-candidates.csv', index=False)
        top_event.append(run_one(f'top3_{variant}_event', top, mode='event'))
        top_portfolio[variant] = run_one(f'top3_{variant}_portfolio', top)
    add_rows = [run_one(f'add_{v}', ranked, add=v) for v in ADDS]
    exit_rows = [run_one(f'exit_{v}', ranked, exit_rule=v) for v in EXITS]
    decisions = dict(rank=assess_stage(top_event[1:],top_event[0],'rank'),
                     add=assess_stage(add_rows[1:],baseline,'add'),
                     exit=assess_stage(exit_rows[3:],baseline,'exit'))
    intervals = []
    for row in top_event[1:]:
        delta = daily_win_difference(trades_by_id[row['candidate_id']], trades_by_id[top_event[0]['candidate_id']])
        delta = delta.loc[(delta.index.year>=2021)&(delta.index.year<=2024)]
        cal = pd.DatetimeIndex([d for d in calendar if 2021<=d.year<=2024])
        for length in (20,40):
            intervals.append(dict(candidate_id=row['candidate_id'], **calendar_bootstrap(delta,cal,block_length=length)))
    pd.DataFrame(intervals).to_csv(output/'rank_win_intervals.csv',index=False)
    decision = decisions['rank']
    if decision['selected']:
        selected_ci = [r for r in intervals if r['candidate_id']==decision['selected']]
        variant = decision['selected'].removeprefix('top3_').removesuffix('_event')
        p, b = top_portfolio[variant], top_portfolio['baseline']
        decision['gates'].update(
            paired_intervals_positive=all(r['status']=='ok' and r['observed_dates']>=30 and r['lower']>0 for r in selected_ci),
            portfolio_return_not_lower=p['annualized_return']>=b['annualized_return'],
            portfolio_drawdown_not_larger=p['max_drawdown']<=b['max_drawdown'])
        decision['passed'] = all(decision['gates'].values())
    decisions['official_strategy'] = 'D23 unchanged; retrospective research only'
    _write_json(output/'decisions.json',decisions)
    if all(decisions[s]['passed'] for s in ('rank','add','exit')):
        variant = decisions['rank']['selected'].removeprefix('top3_').removesuffix('_event')
        combo = run_one('combined_challenger', rank_top_three(ranked,state,variant),
                        add=decisions['add']['selected'].removeprefix('add_'),
                        exit_rule=decisions['exit']['selected'].removeprefix('exit_'))
        decisions['combined_vs_d23'] = dict(return_higher=combo['annualized_return']>baseline['annualized_return'],
                                           drawdown_lower=combo['max_drawdown']<baseline['max_drawdown'])
        _write_json(output/'decisions.json',decisions)
    metadata.update(status='complete', version='d31.v1', baseline_parity=parity,
                    elapsed_seconds=time.perf_counter()-started, costs=costs.to_dict(),
                    code_hashes={p.name:_sha256(p) for p in (Path(__file__),Path(__file__).with_name('strategy_one_d31_rules.py'))},
                    spec_sha256=_sha256(output/'SPEC.md'),
                    output_hashes={str(p.relative_to(output)):_sha256(p) for p in output.rglob('*') if p.is_file() and p.name!='manifest.json'})
    _write_json(output/'manifest.json',metadata)
    return decisions


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,default=OUTPUT)
    args = parser.parse_args()
    print(json.dumps(run_study(args.output),ensure_ascii=False,indent=2))
