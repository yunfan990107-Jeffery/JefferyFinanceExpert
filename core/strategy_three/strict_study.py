"""Strict-four B1 ablation, reusing frozen indicators and exact volume warmup."""
from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
import time

import duckdb
import numpy as np
import pandas as pd

from core.quant.factors.zg_b1 import B1_V1
from core.strategy_three.controls import _manifest_parts
from core.strategy_three.study import OUTPUT, metrics
from core.strategy_two.events import StockReplay
from core.strategy_two.inputs import ROOT, sha256_file, _write_json


def strict_four(frame, history):
    """Cached, fully warmed white/yellow/J plus full-history canonical volume rules."""
    current = frame.reset_index(drop=True)
    if current.empty or current.ts_code.nunique() != 1:
        raise ValueError('one stock required')
    dates = pd.DatetimeIndex(current.trade_date)
    if dates.has_duplicates or not dates.is_monotonic_increasing:
        raise ValueError('unique increasing stock dates required')
    prior = history.reset_index(drop=True)
    if len(prior):
        if prior.ts_code.nunique() != 1 or prior.ts_code.iloc[0] != current.ts_code.iloc[0]:
            raise ValueError('history stock differs')
        old_dates = pd.DatetimeIndex(prior.trade_date)
        if old_dates.has_duplicates or not old_dates.is_monotonic_increasing or old_dates[-1] >= dates[0]:
            raise ValueError('history must be unique, ordered and strictly before current dates')
    defaults = {p.name: p.default for p in B1_V1.params}
    volume = pd.concat([prior.volume_shares, current.volume_shares], ignore_index=True).astype(float)
    if not np.isfinite(volume).all() or volume.lt(0).any():
        raise ValueError('invalid volume history')
    mean = volume.rolling(defaults['volume_ma_period'], min_periods=1).mean().replace(0., np.nan)
    maximum = (volume/mean).rolling(defaults['spike_lookback'], min_periods=1).max().iloc[len(prior):].reset_index(drop=True)
    hit = (current.white_line.gt(current.yellow_line) & current.j_value.lt(defaults['j_threshold'])
        & current.continuous_close.gt(current.yellow_line) & maximum.ge(defaults['spike_ratio'])
        & current.research_eligible.fillna(False))
    return current[['ts_code', 'trade_date']].assign(strict_four=hit.fillna(False).astype(bool),
        max_volume_ratio_30d_in_5d=maximum)


def policy_specs():
    return [dict(id=f'strict_four_h{h}', entry_field='strict_four', horizon=h, exit_mode='fixed') for h in (10, 20)]


def summarize(new_events, archived, cutoff, output):
    events = pd.concat([new_events, archived], ignore_index=True)
    events['signal_date'] = pd.to_datetime(events.signal_date).dt.date
    events = events.loc[events.signal_date <= cutoff]
    rows, annual, periods = [], [], []
    for policy in ('strict_four_h10', 'strict_four_h20', 'strict_plus_v2_h10', 'strict_plus_v2_h20'):
        group = events.loc[events.policy.eq(policy)]
        row = dict(policy=policy, **metrics(group))
        closed = group.loc[group.status.eq('closed')]
        row['date_equal_closed_mean_10'] = float(closed.groupby('signal_date').return_10.mean().mean()) if len(closed) else None
        yearly = []
        for year in range(2016, 2027):
            subset = group.loc[pd.to_datetime(group.signal_date).dt.year.eq(year)]
            item = dict(policy=policy, year=year, **metrics(subset))
            annual.append(item); yearly.append(item)
        row['positive_years_2021_2025'] = sum(2021 <= r['year'] <= 2025 and (r['mean_net_10'] or 0) > 0 for r in yearly)
        row['screening_target_pass'] = ((row['win_rate'] or 0) >= .55 and (row['mean_net_10'] or 0) >= .02
            and (row['profit_factor'] or 0) >= 1.5 and (row['mean_net_20'] or 0) > 0
            and row['closed_trades'] >= 500 and row['signal_days'] >= 100 and row['positive_years_2021_2025'] >= 4)
        row['origin'] = 'new_strict_four_replay' if policy.startswith('strict_four') else 'unchanged_legacy_v2_events'
        rows.append(row)
        for name, low, high in (('2016-2020', 2016, 2020), ('2021-onward', 2021, 2026)):
            part = group.loc[pd.to_datetime(group.signal_date).dt.year.between(low, high)]
            periods.append(dict(policy=policy, period=name, **metrics(part)))
    summary = pd.DataFrame(rows)
    summary.to_csv(output/'summary.csv', index=False)
    pd.DataFrame(annual).to_csv(output/'annual.csv', index=False)
    pd.DataFrame(periods).to_csv(output/'periods.csv', index=False)
    return summary


def run(bundle, reference, database, output):
    bundle, reference, database, output = (Path(p).resolve() for p in (bundle, reference, database, output))
    if output.exists():
        raise FileExistsError('fresh output required')
    source = json.loads((bundle/'manifest.json').read_text(encoding='utf-8'))
    old = json.loads((reference/'manifest.json').read_text(encoding='utf-8'))
    if old['input_manifest_sha256'] != sha256_file(bundle/'manifest.json'):
        raise ValueError('reference uses different input bundle')
    features = _manifest_parts(bundle, source)
    labels = _manifest_parts(reference, old)
    identities = {str(p): sha256_file(p) for p in (bundle/'manifest.json', reference/'manifest.json',
        OUTPUT/'STRICT-B1-PROTOCOL.md', Path(__file__), ROOT/'core/strategy_three/study.py')}
    for name, digest in {**source['code_hashes'], **source['dependencies']['current_hashes'], **old['code_hashes']}.items():
        path = ROOT/name
        if sha256_file(path) != digest:
            raise ValueError('frozen dependency drift: '+name)
        identities[str(path)] = digest
    for name, digest in source['snapshot_hashes'].items():
        if sha256_file(bundle/name) != digest:
            raise ValueError('action/master snapshot drift')
    for name, digest in old['summary_hashes'].items():
        if sha256_file(reference/name) != digest:
            raise ValueError('reference summary drift')
    wal = Path(str(database)+'.wal')
    if sha256_file(database) != source['source_sha256'] or (wal.exists() and wal.stat().st_size):
        raise ValueError('source database drift or active WAL')
    output.mkdir(parents=True)
    manifest = dict(status='running', phase='signals', source_bundle=str(bundle), reference_run=str(reference),
        source_database=str(database), source_sha256=source['source_sha256'], source_identities=identities,
        calendar=source['calendar'], evaluation_signal_end=source['evaluation_signal_end'],
        diagnostic_subset=False, policies=policy_specs(), signal_parts=[], history_parts=[], event_parts=[],
        raw_strict_signals=0, rows=0, counts={s['id']: dict(raw_signals=0, held_skips=0, attempts=0, status={}) for s in policy_specs()},
        costs=old['costs'], stress_slippage_rate=.002, full_cost_resimulation_20bp=False,
        historical_exploratory=True, goal_complete=False, production_changed=False)
    _write_json(output/'manifest.json', manifest)
    started = time.monotonic()
    connection = duckdb.connect(str(database), read_only=True)
    try:
        for index, path in enumerate(features):
            data = pd.read_parquet(path)
            codes = sorted(data.ts_code.unique())
            history = connection.execute('''SELECT ts_code,trade_date,vol*100.0 AS volume_shares
                FROM raw_daily WHERE trade_date>=? AND trade_date<? AND ts_code IN (SELECT unnest(?))
                ORDER BY ts_code,trade_date''', [source['history_start'], source['start'], codes]).df()
            history['trade_date'] = pd.to_datetime(history.trade_date).dt.date
            by_code = dict(tuple(history.groupby('ts_code', sort=False)))
            pieces = []
            for code, stock in data.groupby('ts_code', sort=True):
                stock = stock.sort_values('trade_date').reset_index(drop=True)
                result = strict_four(stock, by_code.get(code, history.iloc[:0]))
                if (stock.legacy_v2 & ~result.strict_four).any():
                    raise ValueError('legacy v2 is not a subset of strict four')
                pieces.append(result)
            signals = pd.concat(pieces, ignore_index=True)
            signal_path, history_path = output/f'signals-{index:04d}.parquet', output/f'volume-history-{index:04d}.parquet'
            signals.to_parquet(signal_path, index=False)
            history.to_parquet(history_path, index=False)
            manifest['signal_parts'].append(dict(path=signal_path.name, rows=len(signals), sha256=sha256_file(signal_path)))
            manifest['history_parts'].append(dict(path=history_path.name, rows=len(history), sha256=sha256_file(history_path)))
            manifest['raw_strict_signals'] += int(signals.strict_four.sum())
            manifest['rows'] += len(signals)
            _write_json(output/'manifest.json', manifest)
            print(json.dumps(dict(phase='strict_signals', parts=index+1, signals=manifest['raw_strict_signals'])), flush=True)
    except Exception as error:
        manifest.update(status='failed', error=f'{type(error).__name__}: {error}')
        _write_json(output/'manifest.json', manifest)
        raise
    finally:
        connection.close()
    try:
        if sha256_file(database) != source['source_sha256'] or (wal.exists() and wal.stat().st_size):
            raise ValueError('database changed during signal build')
        manifest['phase'] = 'events'
        _write_json(output/'signal-freeze.json', dict(signal_parts=manifest['signal_parts'], history_parts=manifest['history_parts'],
            source_identities=identities, raw_strict_signals=manifest['raw_strict_signals'], rows=manifest['rows']))
        manifest['signal_freeze_sha256'] = sha256_file(output/'signal-freeze.json')
        _write_json(output/'manifest.json', manifest)
        master = pd.read_parquet(bundle/'master.parquet')
        delist = {r.ts_code: None if pd.isna(r.delist_date) else pd.Timestamp(r.delist_date).date() for r in master.itertuples(index=False)}
        actions = pd.read_parquet(bundle/'actions.parquet')
        action_map = dict(tuple(actions.groupby('ts_code', sort=False)))
        calendar = [pd.Timestamp(d).date() for d in source['calendar']]
        for index, (path, spec) in enumerate(zip(features, manifest['signal_parts'])):
            data = pd.read_parquet(path)
            frozen = pd.read_parquet(output/spec['path'])
            data = data.merge(frozen[['ts_code', 'trade_date', 'strict_four']], on=['ts_code', 'trade_date'], validate='one_to_one')
            if len(data) != spec['rows']:
                raise ValueError('signal join row loss')
            rows = []
            for code, stock in data.groupby('ts_code', sort=True):
                replay = StockReplay(stock, calendar, action_map.get(code), delist_date=delist.get(code))
                for policy in policy_specs():
                    events, skipped = replay.signals('strict_four', horizon=policy['horizon'])
                    count = manifest['counts'][policy['id']]
                    count['raw_signals'] += len(events)+skipped
                    count['held_skips'] += skipped
                    count['attempts'] += len(events)
                    states = Counter(count['status']); states.update(e['status'] for e in events)
                    count['status'] = dict(states)
                    rows.extend(dict(policy=policy['id'], **e) for e in events)
            if rows:
                target = output/f'events-{index:04d}.parquet'
                pd.DataFrame(rows).to_parquet(target, index=False)
                manifest['event_parts'].append(dict(path=target.name, rows=len(rows), sha256=sha256_file(target)))
            _write_json(output/'manifest.json', manifest)
            print(json.dumps(dict(phase='strict_events', parts=index+1, attempts=sum(p['rows'] for p in manifest['event_parts']),
                seconds=round(time.monotonic()-started, 2))), flush=True)
        for count in manifest['counts'].values():
            if count['raw_signals'] != manifest['raw_strict_signals'] or count['attempts'] != sum(count['status'].values()):
                raise ValueError('signal/attempt/status mass mismatch')
        connection = duckdb.connect()
        try:
            archived = connection.read_parquet(labels).filter("policy IN ('legacy_v2_h10','legacy_v2_h20')").df()
        finally:
            connection.close()
        archived['policy'] = archived.policy.str.replace('legacy_v2_', 'strict_plus_v2_', regex=False)
        archived.to_parquet(output/'strict-plus-v2-events.parquet', index=False)
        events = pd.concat([pd.read_parquet(output/p['path']) for p in manifest['event_parts']], ignore_index=True)
        result = summarize(events, archived, pd.Timestamp(source['evaluation_signal_end']).date(), output)
        reference_summary = pd.read_csv(reference/'summary.csv').set_index('policy')
        for row in result.loc[result.policy.str.startswith('strict_plus_v2')].itertuples(index=False):
            original = reference_summary.loc[row.policy.replace('strict_plus_v2_', 'legacy_v2_')]
            for field in ('attempts', 'closed_trades', 'win_rate', 'mean_net_10', 'mean_net_20', 'profit_factor'):
                if not np.isclose(getattr(row, field), original[field], rtol=0, atol=1e-11, equal_nan=True):
                    raise ValueError('reference result arithmetic mismatch')
        for name, digest in identities.items():
            if sha256_file(Path(name)) != digest:
                raise ValueError('code/input/protocol drift during run')
        names = ('summary.csv', 'annual.csv', 'periods.csv', 'strict-plus-v2-events.parquet')
        manifest.update(status='complete', phase='complete', elapsed_seconds=round(time.monotonic()-started, 3),
            output_hashes={name: sha256_file(output/name) for name in names}, reference_result_parity=True,
            screening_passes=int(result.screening_target_pass.sum()))
        _write_json(output/'manifest.json', manifest)
        return manifest
    except Exception as error:
        manifest.update(status='failed', error=f'{type(error).__name__}: {error}')
        _write_json(output/'manifest.json', manifest)
        raise


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--bundle', type=Path, default=ROOT/'data/strategy_three/2026-10-25-b1-v1')
    parser.add_argument('--reference', type=Path, default=OUTPUT/'events-v1')
    parser.add_argument('--database', type=Path, default=ROOT/'data/quant/quant.duckdb')
    parser.add_argument('--output', type=Path, default=OUTPUT/'strict-b1-v1')
    args = parser.parse_args()
    result = run(args.bundle, args.reference, args.database, args.output)
    print(json.dumps({key: result[key] for key in ('status', 'raw_strict_signals', 'elapsed_seconds', 'screening_passes')}), flush=True)
