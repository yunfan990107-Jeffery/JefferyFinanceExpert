"""Fixed context diagnostics of existing brick events, not a new trading policy."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import time

import duckdb
import numpy as np
import pandas as pd

from core.strategy_two.analysis import block_interval, holm
from core.strategy_two.double5_complement import verify_dependency_hashes
from core.strategy_two.inputs import sha256_file, _write_json

CACHE = Path('data/strategy_two/2026-10-22-brick-v1')
OLD = Path('research/backtests/2026-10-22-strategy-two-brick')
OUTPUT = Path('research/backtests/2026-10-24-brick-context')
STRUCTURES = ('above_yellow_pullback', 'above_yellow_extension',
              'below_yellow_rebound', 'below_yellow_weak')
SCENES = tuple(m+'__'+s for m in ('improving', 'nonimproving') for s in STRUCTURES)


def market_context(daily, calendar):
    dates = pd.DatetimeIndex(calendar)
    if dates.empty or dates.has_duplicates or not dates.is_monotonic_increasing:
        raise ValueError('invalid calendar')
    work = daily.copy()
    work['trade_date'] = pd.to_datetime(work.trade_date)
    if work.trade_date.duplicated().any():
        raise ValueError('duplicate market date')
    result = work.set_index('trade_date').reindex(dates)
    result.index.name = 'trade_date'
    result['breadth_change5'] = result.breadth-result.breadth.shift(5)
    return result.reset_index()


def classify_context(frame):
    result = frame.copy()
    above = result.close_above_yellow.eq(True).fillna(False).to_numpy(bool)
    positive = result.trend20.gt(0).fillna(False).to_numpy(bool)
    known = result.close_above_yellow.notna() & result.trend20.notna()
    result['stock_structure'] = np.select(
        [above & ~positive, above & positive, ~above & positive],
        STRUCTURES[:3], default=STRUCTURES[3])
    result.loc[~known, 'stock_structure'] = 'unknown'
    improving = result.breadth_change5.gt(0).fillna(False)
    result['market_state'] = np.where(improving, 'improving', 'nonimproving')
    result.loc[result.breadth_change5.isna(), 'market_state'] = 'unknown'
    result['scene'] = result.market_state+'__'+result.stock_structure
    result.loc[result.market_state.eq('unknown') | result.stock_structure.eq('unknown'), 'scene'] = 'unknown'
    result['vol_group'] = np.where(result.vol20.gt(result.vol_median).fillna(False), 'high', 'low')
    result.loc[result.vol20.isna() | result.vol_median.isna(), 'vol_group'] = 'unknown'
    return result


def _mean(series):
    values = pd.to_numeric(series, errors='raise').replace([np.inf, -np.inf], np.nan).dropna()
    return float(values.mean()) if len(values) else None


def metrics(group):
    closed = group.loc[group.target_status.eq('closed') & group.entry_quantity.gt(0)]
    wins = closed.loc[closed.target_point_10.gt(0), 'target_point_10']
    losses = closed.loc[closed.target_point_10.lt(0), 'target_point_10']
    return dict(attempts=len(group), signal_days=group.signal_date.nunique(), closed_trades=len(closed),
        win_rate=_mean(closed.target_point_10.gt(0)), mean_net_10=_mean(closed.target_point_10),
        mean_net_20=_mean(closed.target_point_20),
        median_net_10=float(closed.target_point_10.median()) if len(closed) else None,
        p05_net_10=float(closed.target_point_10.quantile(.05)) if len(closed) else None,
        payoff_ratio=float(-wins.mean()/losses.mean()) if len(wins) and len(losses) else None,
        mean_target_10=_mean(group.target_point_10), mean_control_10=_mean(group.control_point_10),
        increment_10=_mean(group.increment_10), increment_20=_mean(group.increment_20),
        date_equal_increment_10=_mean(group.groupby('signal_date').increment_10.mean()),
        clean_pairs=int(group.clean_pair.sum()), clean_increment_10=_mean(group.loc[group.clean_pair, 'increment_10']),
        matching_coverage=_mean(group.matched), rejected=int(group.target_status.eq('rejected').sum()),
        unclosed=int(group.target_open.sum()),
        mean_breadth=_mean(group.breadth), mean_vol20=_mean(group.vol20))


def evaluate(events, calendar):
    rows, annual, periods, diagnostics = [], [], [], []
    full_dates = pd.DatetimeIndex(calendar)
    for policy in ('naked_h5', 'naked_h2'):
        mother = events.loc[events.policy.eq(policy)]
        for scene in (*SCENES, 'unknown'):
            part = mother.loc[mother.scene.eq(scene)]
            row = dict(policy=policy, scene=scene, **metrics(part))
            if policy == 'naked_h5' and scene != 'unknown':
                interval = block_interval(part, calendar, seed=20261024)
                row.update(ci_low=interval['low'], ci_high=interval['high'], p_value=interval['p_value'])
            rows.append(row)
            for year in range(2016, 2027):
                group = part.loc[pd.to_datetime(part.signal_date).dt.year.eq(year)]
                annual.append(dict(policy=policy, scene=scene, year=year, **metrics(group)))
            for label, low, high in (('2016-2020', 2016, 2020), ('2021-onward', 2021, 2026)):
                group = part.loc[pd.to_datetime(part.signal_date).dt.year.between(low, high)]
                periods.append(dict(policy=policy, scene=scene, period=label, **metrics(group)))
        for vol in ('low', 'high', 'unknown'):
            diagnostics.append(dict(policy=policy, vol_group=vol, **metrics(mother.loc[mother.vol_group.eq(vol)])))
    primary = [row for row in rows if row['policy'] == 'naked_h5' and row['scene'] != 'unknown']
    for row, adjusted in zip(primary, holm([row['p_value'] for row in primary], family_size=8)):
        row['holm_p_8'] = adjusted
        positive_years = sum(r['policy'] == 'naked_h5' and r['scene'] == row['scene']
            and 2021 <= r['year'] <= 2025 and r['increment_10'] is not None and r['increment_10'] > 0
            for r in annual)
        row['positive_years_2021_2025'] = positive_years
        def positive(value):
            return value is not None and np.isfinite(value) and value > 0
        checks = dict(mean_net_10_positive=positive(row['mean_net_10']),
            mean_net_20_positive=positive(row['mean_net_20']),
            increment_lower_positive=positive(row['ci_low']), holm_below_05=adjusted < .05,
            clean_increment_positive=positive(row['clean_increment_10']),
            four_positive_years=positive_years >= 4,
            sufficient_support=row['closed_trades'] >= 500 and row['signal_days'] >= 100)
        checks = {name: bool(value) for name, value in checks.items()}
        row['research_queue_pass'] = all(checks.values())
        row['gate_checks'] = json.dumps(checks, sort_keys=True)
    return pd.DataFrame(rows), pd.DataFrame(annual), pd.DataFrame(periods), pd.DataFrame(diagnostics)


def run(output=OUTPUT/'run-v1'):
    output = Path(output)
    if output.exists():
        raise FileExistsError('fresh output required')
    started = time.monotonic()
    protocol = OUTPUT/'PROTOCOL.md'
    identities = {str(protocol): sha256_file(protocol), str(Path(__file__)): sha256_file(Path(__file__))}
    source = json.loads((CACHE/'manifest.json').read_text(encoding='utf-8'))
    assert source['status'] == 'complete' and not source['diagnostic_subset']
    dependencies = verify_dependency_hashes(source['code_hashes'])
    parts = []
    for entry in source['parts']:
        path = CACHE/entry['path']
        if sha256_file(path) != entry['sha256']:
            raise ValueError('feature shard drift')
        parts.append(str(path))
    labels = OLD/'evaluation-v1/paired-events.parquet'
    evaluation = json.loads((labels.parent/'manifest.json').read_text(encoding='utf-8'))
    if sha256_file(labels) != evaluation['outputs']['paired-events.parquet']:
        raise ValueError('paired outcome labels drift')
    events_manifest = OLD/'events-v1/manifest.json'
    if sha256_file(events_manifest) != evaluation['target_manifest_sha256']:
        raise ValueError('event calendar identity drift')
    event_source = json.loads(events_manifest.read_text(encoding='utf-8'))
    calendar = pd.to_datetime(event_source['calendar'])
    cutoff = pd.Timestamp(evaluation['evaluation_signal_end'])
    eval_calendar = [d.date() for d in calendar if d <= cutoff]
    for path in (CACHE/'manifest.json', labels.parent/'manifest.json', labels, events_manifest,
                 Path(__file__).with_name('double5_complement.py'), Path(__file__).with_name('analysis.py')):
        identities[str(path)] = sha256_file(path)
    connection = duckdb.connect()
    try:
        connection.read_parquet(parts).create_view('features')
        daily = connection.execute('SELECT trade_date,avg(CAST(trend20>0 AS DOUBLE)) breadth,'
            'median(vol20) vol_median FROM features WHERE research_eligible GROUP BY trade_date ORDER BY trade_date').df()
        market = market_context(daily, calendar)
        connection.register('market', market)
        connection.read_parquet(str(labels)).create_view('labels')
        data = connection.execute("SELECT p.*,f.close_above_yellow,f.trend20,f.vol20,"
            "m.breadth,m.breadth_change5,m.vol_median FROM labels p "
            "LEFT JOIN features f ON f.ts_code=p.ts_code AND f.trade_date=p.signal_date "
            "LEFT JOIN market m ON m.trade_date=p.signal_date "
            "WHERE p.policy IN ('naked_h5','naked_h2') AND p.signal_date<=?", [cutoff.date()]).df()
    finally:
        connection.close()
    if data.duplicated(['policy', 'ts_code', 'signal_date']).any():
        raise ValueError('duplicate event after context join')
    data['signal_date'] = pd.to_datetime(data.signal_date).dt.date
    events = classify_context(data)
    if events[['close_above_yellow', 'trend20', 'vol20']].isna().any().any():
        raise ValueError('missing exact stock-day feature')
    original_summary = {r['policy']: r for r in evaluation['summary']}
    for policy in ('naked_h5', 'naked_h2'):
        actual = metrics(events.loc[events.policy.eq(policy)])
        expected = original_summary[policy]
        if actual['closed_trades'] != expected['closed_trades'] or not np.isclose(
                actual['mean_net_10'], expected['mean_closed_trade'], rtol=0, atol=1e-12):
            raise ValueError('mother policy parity failed')
    print('[brick context] input/label parity verified', len(events), flush=True)
    tables = evaluate(events, eval_calendar)
    for path, digest in identities.items():
        if sha256_file(Path(path)) != digest:
            raise ValueError('source/code changed during evaluation')
    output.mkdir(parents=True)
    for name, table in zip(('summary', 'annual', 'periods', 'volatility'), tables):
        table.to_csv(output/(name+'.csv'), index=False)
    market.to_csv(output/'market_context.csv', index=False)
    events.groupby(['policy', 'scene'], dropna=False).size().rename('attempts').reset_index().to_csv(output/'coverage.csv', index=False)
    manifest = dict(status='complete', identities=identities, feature_parts_checked=len(parts),
        dependencies=dependencies, rows=len(events), calendar=list(map(str, eval_calendar)),
        scene_count=8, historical_not_out_of_sample=True, subgroup_not_new_policy_replay=True,
        database_opened=False, production_changed=False,
        elapsed_seconds=round(time.monotonic()-started, 3),
        output_hashes={p.name: sha256_file(p) for p in sorted(output.iterdir()) if p.is_file()})
    _write_json(output/'manifest.json', manifest)
    print(json.dumps({k: manifest[k] for k in ('status', 'rows', 'elapsed_seconds')}), flush=True)
    return manifest


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=OUTPUT/'run-v1')
    run(parser.parse_args().output)
