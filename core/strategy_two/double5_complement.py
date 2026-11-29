"""Bounded, retrospective brick-state ablation of frozen Strategy One inputs.

No database, new parameters, production changes, or independent-alpha claims.
Run: python -B -m core.strategy_two.double5_complement
"""
from __future__ import annotations

import argparse
from dataclasses import replace
from datetime import date
import gc
import importlib.util
import json
from pathlib import Path
import time

import duckdb
import numpy as np
import pandas as pd

from core.strategy_two.inputs import sha256_file, _write_json


SOURCE = Path('research/backtests/2026-10-19-d56-final-validation')
CACHE = Path('data/strategy_two/2026-10-22-brick-v1')
OUTPUT = Path('research/backtests/2026-10-24-double5-brick')
KEYS = ['ts_code', 'trade_date']
PRICES = ['close', 'continuous_high', 'continuous_low', 'continuous_close']
MODES = ('baseline', 'red_only', 'nonred_only')
PERIODS = (('background', 2016, 2026), ('2016-2020', 2016, 2020),
           ('2021-2024', 2021, 2024), ('2025-2026', 2025, 2026),
           ('2021-onward', 2021, 2026))


def _keys(frame):
    work = frame.copy()
    work['trade_date'] = pd.to_datetime(work.trade_date).dt.date
    if work.duplicated(KEYS).any():
        raise ValueError('duplicate stock/date keys')
    return work


def attach_brick(ranked, bars, features):
    """Exact signal-day join; missing indicators remain an explicit third state."""
    ranked, bars, features = (_keys(f) for f in (ranked, bars, features))
    quotes = ranked[KEYS].merge(bars[KEYS+PRICES], on=KEYS, how='left', validate='one_to_one')
    if quotes[PRICES].isna().any().any():
        raise ValueError('signal price missing from frozen Strategy One bars')
    joined = quotes.merge(features[KEYS+PRICES+['is_red', 'observed_history']],
                          on=KEYS, how='left', validate='one_to_one', suffixes=('', '_brick'),
                          indicator=True)
    present = joined['_merge'].eq('both')
    for col in PRICES:
        if not np.isclose(joined.loc[present, col], joined.loc[present, col+'_brick'],
                          rtol=1e-10, atol=1e-8).all():
            raise ValueError('brick source price mismatch: '+col)
    valid = present & joined.is_red.notna() & joined.observed_history.ge(114)
    state = np.full(len(joined), 'unknown', dtype=object)
    state[valid & joined.is_red.eq(True)] = 'red'
    state[valid & joined.is_red.eq(False)] = 'nonred'
    ranked['brick_state'] = state
    ranked['brick_observed_history'] = joined.observed_history.to_numpy()
    return ranked


def filter_ranked(frame, mode):
    if mode not in MODES:
        raise ValueError('unregistered mode: '+mode)
    result = frame.copy(deep=True)
    if mode != 'baseline':
        result['entry_hit'] = result.entry_hit & result.brick_state.eq(
            'red' if mode == 'red_only' else 'nonred')
    return result


def episode_groups(trades):
    """Input must be closed episodes; open/rejected attempts are not zero returns."""
    rows = []
    for state, part in trades.groupby('brick_state', sort=True, dropna=False):
        returns = part.return_pct.astype(float)
        if not np.isfinite(returns).all() or not np.isfinite(part.net_pnl).all():
            raise ValueError('nonfinite closed episode')
        wins, losses = returns[part.net_pnl.gt(0)], returns[part.net_pnl.lt(0)]
        rows.append(dict(brick_state=state, closed_trades=len(part),
            win_rate=float(part.net_pnl.gt(0).mean()), mean_return_pct=float(returns.mean()),
            median_return_pct=float(returns.median()), stop_rate=float(part.exit_reason.eq('stop_loss').mean()),
            payoff_ratio=float(-wins.mean()/losses.mean()) if len(wins) and len(losses) else None))
    return pd.DataFrame(rows)


def group_difference(trades, calendar, *, samples=2000, block=60, seed=20261024):
    """Event-weighted red-minus-nonred means, clustered on full-calendar blocks."""
    dates = pd.DatetimeIndex(calendar)
    if dates.empty or dates.has_duplicates or not dates.is_monotonic_increasing:
        raise ValueError('invalid calendar')
    if samples < 1 or block < 1:
        raise ValueError('invalid bootstrap settings')
    work = trades.copy()
    work['signal_date'] = pd.to_datetime(work.signal_date)
    if not work.signal_date.isin(dates).all() or not np.isfinite(work.return_pct).all():
        raise ValueError('episode outside calendar or invalid return')
    arrays = []
    for state in ('red', 'nonred'):
        part = work.loc[work.brick_state.eq(state)]
        daily = part.groupby('signal_date').return_pct.agg(['sum', 'count']).reindex(dates, fill_value=0)
        arrays.append((daily['sum'].to_numpy(float), daily['count'].to_numpy(float)))
    result = dict(difference_pp=None, ci_low_pp=None, ci_high_pp=None,
                  samples=samples, block=min(block, len(dates)), seed=seed, valid_draws=0)
    if any(count.sum() == 0 for _, count in arrays):
        return result
    result['difference_pp'] = float(arrays[0][0].sum()/arrays[0][1].sum()
                                    - arrays[1][0].sum()/arrays[1][1].sum())
    rng = np.random.default_rng(seed)
    draws = []
    length = result['block']
    for _ in range(samples):
        starts = rng.integers(0, len(dates)-length+1, size=int(np.ceil(len(dates)/length)))
        ix = (starts[:, None]+np.arange(length)).ravel()[:len(dates)]
        if all(count[ix].sum() > 0 for _, count in arrays):
            draws.append(arrays[0][0][ix].sum()/arrays[0][1][ix].sum()
                         - arrays[1][0][ix].sum()/arrays[1][1][ix].sum())
    if len(draws) >= 2:
        low, high = np.quantile(draws, [.025, .975])
        result.update(ci_low_pp=float(low), ci_high_pp=float(high), valid_draws=len(draws))
    return result


def verify_dependency_hashes(expected):
    """Reuse the old exact audit-only exception, never allow new feature drift."""
    from core.strategy_two.verify import AUDIT_ONLY_CORRECTION
    proof = dict(reviewed_audit_correction=[], current_hashes={})
    for path, digest in expected.items():
        current = sha256_file(Path(path))
        proof['current_hashes'][path] = current
        if current != digest:
            if path == 'core/strategy_two/inputs.py' and (digest, current) == AUDIT_ONLY_CORRECTION:
                proof['reviewed_audit_correction'].append(path)
            else:
                raise ValueError('frozen brick dependency drift: '+path)
    return proof


def load_inputs():
    """Verify the full frozen snapshot and feature shards before observing outcomes."""
    spec = importlib.util.spec_from_file_location('brick_d56_reproduce', SOURCE/'reproduce.py')
    loader = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(loader)
    prepared = loader.load()  # validates each frozen snapshot hash, never opens DuckDB DB
    record = json.loads((CACHE/'manifest.json').read_text(encoding='utf-8'))
    if record['status'] != 'complete' or record['diagnostic_subset']:
        raise ValueError('complete full-history feature cache required')
    dependencies = verify_dependency_hashes(record['code_hashes'])
    files = []
    for part in record['parts']:
        path = CACHE/part['path']
        if sha256_file(path) != part['sha256']:
            raise ValueError('feature shard drift: '+str(path))
        files.append(str(path))
    connection = duckdb.connect()
    try:
        connection.register('wanted', prepared[2][KEYS])
        connection.read_parquet(files).create_view('features')
        features = connection.execute('SELECT f.ts_code,f.trade_date,'
            + ','.join('f.'+c for c in PRICES)
            + ',f.is_red,f.observed_history FROM features f JOIN wanted w USING(ts_code,trade_date)').df()
    finally:
        connection.close()
    prepared[2] = attach_brick(prepared[2], prepared[1][KEYS+PRICES], features)
    sources = {str(SOURCE/'reproduce.py'): sha256_file(SOURCE/'reproduce.py'),
        str(SOURCE/'round2-label-free/replay_inputs/manifest.json'):
            sha256_file(SOURCE/'round2-label-free/replay_inputs/manifest.json'),
        str(CACHE/'manifest.json'): sha256_file(CACHE/'manifest.json')}
    return prepared, sources, dependencies


def _join_episodes(trades, states):
    work = trades.copy()
    work['signal_date'] = pd.to_datetime(work.signal_date).dt.date
    result = work.merge(states[KEYS+['brick_state']].rename(columns={'trade_date': 'signal_date'}),
                        on=['ts_code', 'signal_date'], how='left', validate='many_to_one')
    if result.brick_state.isna().any():
        raise ValueError('closed episode without exact source signal')
    return result


def _baseline_diagnostic(folder, states, calendar):
    rows, differences = [], []
    for bp in (10, 20):
        trades = _join_episodes(pd.read_csv(SOURCE/f'round2-label-free/D23_slip{bp}/trades.csv'), states)
        trades.to_csv(folder/f'baseline_closed_states_slip{bp}.csv', index=False)
        for label, low, high in PERIODS:
            mask = pd.to_datetime(trades.signal_date).dt.year.between(low, high)
            groups = episode_groups(trades.loc[mask]).assign(period=label, slippage_bp=bp)
            rows.append(groups)
            dates = [d for d in calendar if low <= d.year <= high]
            differences.append(dict(period=label, slippage_bp=bp,
                **group_difference(trades.loc[mask], dates)))
    pd.concat(rows, ignore_index=True).to_csv(folder/'baseline_episode_groups.csv', index=False)
    pd.DataFrame(differences).to_csv(folder/'baseline_group_differences.csv', index=False)


def summarize_accounts(output, calendar):
    from core.quant.research import strategy_one_final_validation as p
    from core.quant.research.calendar_statistics import calendar_bootstrap, holm_adjust
    rows, intervals, annual = [], [], []
    for bp in (10, 20):
        reference = pd.read_csv(output/f'baseline_slip{bp}/equity.csv')
        for mode in MODES:
            name = f'{mode}_slip{bp}'
            folder = output/name
            curve, trades, exposure = (pd.read_csv(folder/(key+'.csv'))
                                       for key in ('equity', 'trades', 'exposures'))
            for label, low, high in PERIODS:
                part = trades.loc[pd.to_datetime(trades.exit_date).dt.year.between(low, high)]
                exp = exposure.loc[pd.to_datetime(exposure.trade_date).dt.year.between(low, high)]
                wins, losses = part.loc[part.net_pnl.gt(0), 'return_pct'], part.loc[part.net_pnl.lt(0), 'return_pct']
                rows.append(dict(account=name, period=label, **p.summarize_curve(curve, low, high),
                    closed_trades=len(part), win_rate=float(part.net_pnl.gt(0).mean()),
                    mean_return_pct=float(part.return_pct.mean()), median_return_pct=float(part.return_pct.median()),
                    stop_rate=float(part.exit_reason.eq('stop_loss').mean()),
                    payoff_ratio=float(-wins.mean()/losses.mean()) if len(wins) and len(losses) else None,
                    average_exposure=float(exp.exposure.mean())))
            for year in range(2016, 2027):
                annual.append(dict(account=name, year=year, **p.summarize_curve(curve, year, year)))
            if mode != 'baseline':
                delta = p.r.paired_log_returns(curve, reference)
                stats = calendar_bootstrap(delta, calendar, samples=2000, block_length=60, seed=20261024)
                intervals.append(dict(account=name, reference=f'baseline_slip{bp}', **stats))
    for row, adjusted in zip(intervals, holm_adjust([r['p_centered'] for r in intervals])):
        row['holm_p_4'] = adjusted
    pd.DataFrame(rows).to_csv(output/'comparison.csv', index=False)
    pd.DataFrame(annual).to_csv(output/'annual.csv', index=False)
    pd.DataFrame(intervals).to_csv(output/'account_intervals.csv', index=False)


def run(output=OUTPUT/'run-v1'):
    from core.quant.research import strategy_one_final_validation as p
    from core.quant.research.execution_budget import BudgetAuditEngine
    output = Path(output)
    if output.exists():
        raise FileExistsError('fresh output required: '+str(output))
    output.mkdir(parents=True)
    started = time.monotonic()
    protocol = OUTPUT/'PROTOCOL.md'
    protocol_hash = sha256_file(protocol)
    prepared, sources, dependencies = load_inputs()
    states = prepared[2]
    state_path = output/'candidate_states.csv'
    states.to_csv(state_path, index=False)
    coverage = states.groupby(['entry_hit', 'brick_state'], dropna=False).agg(
        candidates=('ts_code', 'size'), signal_days=('trade_date', 'nunique')).reset_index()
    coverage.to_csv(output/'coverage.csv', index=False)
    manifest = dict(status='running', registered_modes=list(MODES), slippage_bp=[10, 20],
        sources=sources, dependencies=dependencies, protocol_sha256=protocol_hash, database_opened=False,
        code_sha256=sha256_file(Path(__file__)), historical_not_out_of_sample=True,
        production_changed=False, completed=[])
    _write_json(output/'manifest.json', manifest)
    print('[brick complement] verified inputs; candidates', len(states), flush=True)
    _baseline_diagnostic(output, states, prepared[7])
    parity = {}
    for bp in (10, 20):
        for mode in MODES:
            folder = output/f'{mode}_slip{bp}'
            folder.mkdir()
            candidate = list(prepared)
            candidate[2] = filter_ranked(states, mode)
            costs = replace(p.r.CostModel.load_defaults(), slippage_rate=bp/10000)
            provider, _ = p.original_provider(candidate, 'baseline', costs)
            engine = BudgetAuditEngine(candidate[1], 1e6, costs, valuation_field='close',
                                       corporate_actions=candidate[5], cancelled=set())
            p.r._reset_order_counter()
            print('[brick complement] replay', folder.name, flush=True)
            result = engine.run(provider)
            p._save_result(folder, result, provider, engine, costs, manifest['code_sha256'])
            if mode == 'baseline':
                parity[folder.name] = {}
                for key in ('equity', 'fills', 'orders', 'trades', 'exposures'):
                    actual = p.read_csv(folder/(key+'.csv'))
                    expected = p.read_csv(SOURCE/f'round2-label-free/D23_slip{bp}'/(key+'.csv'))
                    pd.testing.assert_frame_equal(actual, expected, check_dtype=False,
                                                  check_exact=False, rtol=0, atol=1e-7)
                    parity[folder.name][key] = len(actual)
                _write_json(output/'baseline_parity.json', parity)
            manifest['completed'].append(folder.name)
            manifest['elapsed_seconds'] = round(time.monotonic()-started, 3)
            _write_json(output/'manifest.json', manifest)
            print('[brick complement] complete', folder.name, manifest['elapsed_seconds'], flush=True)
            del provider, engine, result, candidate
            gc.collect()
    summarize_accounts(output, prepared[7])
    if sha256_file(protocol) != protocol_hash or sha256_file(Path(__file__)) != manifest['code_sha256']:
        raise ValueError('protocol or code changed during run')
    for path, digest in sources.items():
        if sha256_file(Path(path)) != digest:
            raise ValueError('source identity changed during run: '+path)
    for path, digest in dependencies['current_hashes'].items():
        if sha256_file(Path(path)) != digest:
            raise ValueError('dependency changed during run: '+path)
    manifest.update(status='complete', elapsed_seconds=round(time.monotonic()-started, 3),
        output_hashes={str(f.relative_to(output)): sha256_file(f)
                       for f in sorted(output.rglob('*')) if f.is_file() and f.name != 'manifest.json'})
    _write_json(output/'manifest.json', manifest)
    print(json.dumps(dict(status='complete', seconds=manifest['elapsed_seconds'],
                         accounts=manifest['completed'])), flush=True)
    return manifest


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=OUTPUT/'run-v1')
    args = parser.parse_args()
    run(args.output)
