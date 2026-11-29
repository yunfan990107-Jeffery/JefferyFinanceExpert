"""Preregistered entry-alignment correction and stage-specific account replays."""
from dataclasses import asdict
from pathlib import Path
import json
import numpy as np
import pandas as pd

from core.quant.research import strategy_one_d33_rank as r
from core.quant.research.entry_aligned_exit import EntryAlignedExitRules

OUTPUT = Path('research/backtests/2026-10-10-d37-entry-aligned-exit')
D35 = Path('research/backtests/2026-10-10-d35-holding-state')
D36 = Path('research/backtests/2026-10-10-d36-staged-exit')
MODES = ['top3_baseline', 'aligned_ridge1', 'aligned_early5', 'aligned_extend_trend',
         'model_start', 'confirmed_start', 'persistent_failure', 'profit_full', 'profit_half', 'combined']


def frozen_models():
    for source in [r.OUTPUT, D35, D36]:
        manifest = json.loads((source / 'manifest.json').read_text(encoding='utf-8'))
        for name, digest in manifest['output_hashes'].items():
            if r._sha256(source / name) != digest:
                raise ValueError('frozen artifact drift: ' + str(source / name))
    trees = json.loads((D36 / 'learning_audit.json').read_text(encoding='utf-8'))
    ridge = json.loads((D35 / 'learning_audit.json').read_text(encoding='utf-8'))
    for items in [trees['remaining'], trees['forward'], ridge]:
        for row in items:
            cutoff = pd.Timestamp(f"{row['year']}-01-01")
            if pd.Timestamp(row['max_label_date']) >= cutoff:
                raise ValueError('future training label')
            if row.get('max_original_exit') and pd.Timestamp(row['max_original_exit']) >= cutoff:
                raise ValueError('future original exit')
    return dict(remaining={x['year']: x['tree'] for x in trees['remaining']},
                forward={x['year']: x['tree'] for x in trees['forward']},
                ridge={x['year']: x['model'] for x in ridge})


def run():
    OUTPUT.mkdir(parents=True, exist_ok=True)
    models = frozen_models()
    r._write_json(OUTPUT / 'registry.json', dict(trials=MODES,
        spec_sha256=r._sha256(OUTPUT / 'SPEC.md'), formal_strategy='unchanged D23',
        model_training='frozen D35/D36 annual trees and ridge; no refit'))
    print('[D37] preparing fixed Top3 signals and causal state', flush=True)
    spec, bars, ranked, _, strong, actions, benchmark, calendar, metadata = r._prepare(r.QuantSettings.from_env())
    costs = r.CostModel.load_defaults()
    top = r.select_top3(ranked, ranked.rank_score.to_numpy())
    frame = top.loc[top.entry_hit, ['ts_code', 'trade_date', 'entry_hit', 'rank_score']].rename(
        columns={'entry_hit': r.HIT_COLUMN, 'rank_score': r.SCORE_COLUMN})
    engine = r.BacktestEngine(bars, 1e6, costs, valuation_field='close', corporate_actions=actions)
    rows, curves, intervals, audits = [], {}, [], {}
    for mode in MODES:
        print('[D37] ' + mode, flush=True)
        rules = (r._StrategyOneExitRules(spec, frame, bars, params=r.FIXED_EXIT_PARAMS) if mode == 'top3_baseline'
            else EntryAlignedExitRules(spec, frame, bars, params=r.FIXED_EXIT_PARAMS, models=models, mode=mode))
        raw = r._SignalExecutor(spec, frame, rules, costs)
        provider = r.RecentCohortPositionCap(r.RegimePositionCap(raw, strong), rule='any_loss')
        r._reset_order_counter()
        result = engine.run(provider)
        trades = r.add_signal_dates(r.closed_episode_rows(result.fills, result.corporate_actions), result.orders, result.fills)
        metrics = dict(candidate_id=mode, **r.event_metrics(trades, signal_count=len(frame),
            buy_event_count=sum(f.side == r.OrderSide.BUY for f in result.fills)))
        metrics.update(r.compute_metrics(result.equity_curve, result.fills, decisions=result.decisions,
                                        benchmark=benchmark, corporate_actions=result.corporate_actions))
        metrics['research_requests'] = len(getattr(rules, 'requests', []))
        metrics['half_requests'] = sum(x['fraction'] < 1 for x in getattr(rules, 'requests', []))
        for name, (a, b) in r.SEGMENTS.items():
            metrics.update({name + '_' + k: v for k, v in r.portfolio_segment_metrics(result.equity_curve, a, b).items()})
        folder = OUTPUT / mode
        folder.mkdir(exist_ok=True)
        for filename, items in [('fills', result.fills), ('orders', result.orders)]:
            pd.DataFrame([asdict(item) for item in items]).to_csv(folder / (filename + '.csv'), index=False)
        pd.DataFrame(trades).to_csv(folder / 'trades.csv', index=False)
        result.equity_curve.to_csv(folder / 'equity.csv', index=False)
        if mode != 'top3_baseline':
            pd.DataFrame(rules.samples).to_csv(folder / 'state_samples.csv', index=False)
            pd.DataFrame(rules.requests, columns=['ts_code', 'entry_date', 'trade_date', 'reason', 'fraction',
                'shares', 'age', 'current_return', 'peak_return', 'drawdown', 'distance5', 'distance20',
                'volatility', 'momentum']).to_csv(folder / 'research_requests.csv', index=False)
        dates = {o.order_id: o.signal_date for o in result.orders}
        audit = dict(next_open=all(f.trade_date > dates[r.original_order_id(f.order_id)] for f in result.fills),
            buy_lots=all(f.quantity % 100 == 0 for f in result.fills if f.side == r.OrderSide.BUY),
            min_cash=float(result.equity_curve.cash.min()),
            model_observations=getattr(rules, 'observation_count', 0),
            alignment_failures=getattr(rules, 'alignment_failures', 0))
        r._write_json(folder / 'audit.json', audit)
        if not r.execution_check(folder, metrics['closed_event_count']):
            raise ValueError('execution audit failed')
        r._write_json(folder / 'metrics.json', metrics)
        curves[mode] = result.equity_curve
        if mode == 'top3_baseline':
            expected = pd.read_csv(r.OUTPUT / 'rank/comparison.csv').set_index('candidate_id').loc[mode]
            fields = ['annualized_return', 'max_drawdown', 'sharpe', 'closed_event_count', 'event_win_rate', 'average_event_return']
            parity = {k: abs(metrics[k] - expected[k]) < 1e-8 for k in fields}
            if not all(parity.values()):
                raise ValueError('baseline mismatch')
            r._write_json(OUTPUT / 'baseline_parity.json', parity)
        else:
            base_early = curves['top3_baseline'].loc[pd.to_datetime(curves['top3_baseline'].trade_date).dt.year < 2021]
            early = result.equity_curve.loc[pd.to_datetime(result.equity_curve.trade_date).dt.year < 2021]
            audit['learning_curve_equal'] = base_early.equals(early)
            if not audit['learning_curve_equal']:
                raise ValueError('pre-learning curve drift')
            delta = r.paired_log_returns(curves[mode], curves['top3_baseline'])
            for period, lo, hi in [('full', 2016, 2026), ('2021-2024', 2021, 2024), ('2025-2026', 2025, 2026)]:
                part = delta.loc[(delta.index.year >= lo) & (delta.index.year <= hi)]
                intervals.append(dict(candidate_id=mode, period=period, **r.calendar_bootstrap(part, part.index)))
        audits[mode] = audit
        rows.append(metrics)
        pd.DataFrame(rows).to_csv(OUTPUT / 'comparison.csv', index=False)
        print(f"CAGR={metrics['annualized_return']:.4f} DD={metrics['max_drawdown']:.4f} requests={metrics['research_requests']}", flush=True)
    for item, p in zip(intervals, r.holm_adjust([i['p_centered'] for i in intervals])):
        item['holm_p'] = p
    pd.DataFrame(intervals).to_csv(OUTPUT / 'intervals.csv', index=False)
    r._write_json(OUTPUT / 'execution_review.json', audits)
    metadata.update(status='complete', trials=len(rows), formal_strategy='unchanged D23', costs=costs.to_dict(),
        input_hashes=dict(d35_models=r._sha256(D35 / 'learning_audit.json'), d36_models=r._sha256(D36 / 'learning_audit.json')),
        code_hashes={p.name: r._sha256(p) for p in [Path(__file__), Path(__file__).with_name('entry_aligned_exit.py')]},
        output_hashes={str(p.relative_to(OUTPUT)): r._sha256(p) for p in OUTPUT.rglob('*')
                       if p.is_file() and p.name != 'manifest.json'})
    r._write_json(OUTPUT / 'manifest.json', metadata)


if __name__ == '__main__':
    run()
